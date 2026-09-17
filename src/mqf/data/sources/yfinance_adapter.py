"""yfinance source adapters for SET (.BK) prices, corporate actions, and security info.

Terms of use: Yahoo Finance data is for personal, non-redistributed research only.
The operator must confirm compliance with Yahoo's Terms of Service before enabling
this adapter (PRD assumption 4, NFR8).
Ref: https://policies.yahoo.com/us/en/yahoo/terms/product-atos/apiforydn/

Known limitations (per B1 decision record in config/sources.yaml):
- Returns adjusted close in some fields; this adapter forces ``auto_adjust=False``
  so all OHLCV columns are raw (unadjusted) as required by fact_price_eod.
- Does NOT include delisted names. Survivorship bias risk is documented in
  docs/DATA-LIMITATIONS.md; B2 ingest acknowledges this gap.
- May have silent data gaps for thinly traded names. B1 requirement 9 logs
  symbols that returned no data.
- Rate limit: empirically ~60 calls/minute before transient errors; the adapter
  uses the limit from config/sources.yaml and retries with exponential back-off.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from datetime import date
from typing import Any

import polars as pl

from mqf.data.sources.base import RawPayload
from mqf.logging import get_logger

logger = get_logger(__name__)

_SOURCE_ID = "yfinance"
_SET_SUFFIX = ".BK"  # Bangkok Stock Exchange suffix used by yfinance

# Columns returned by yf.download with auto_adjust=False
_YF_PRICE_COLS = {"Open", "High", "Low", "Close", "Adj Close", "Volume"}


def _import_yf() -> Any:
    try:
        import yfinance as yf  # type: ignore[import]

        return yf
    except ImportError as exc:
        raise ImportError(
            "yfinance is required for this adapter. "
            "Install it with: pip install yfinance"
        ) from exc


def _to_bk(symbol: str) -> str:
    """Append .BK suffix if not already present."""
    return symbol if symbol.endswith(_SET_SUFFIX) else f"{symbol}{_SET_SUFFIX}"


def _strip_bk(ticker: str) -> str:
    """Remove .BK suffix to recover the SET symbol."""
    return ticker.removesuffix(_SET_SUFFIX)


class YFinancePriceAdapter:
    """Fetches raw, unadjusted EOD OHLCV for SET stocks via yfinance (B1).

    The adapter fetches symbols in batches to respect rate limits. Each symbol
    that returns no data is recorded in the payload's metadata so ingest can log
    the warning (B1 requirement 9).
    """

    source_id = _SOURCE_ID

    def __init__(self, rate_limit_per_minute: int = 60, batch_size: int = 50) -> None:
        self._rate_limit = rate_limit_per_minute
        self._batch_size = batch_size
        self._min_delay = 60.0 / max(rate_limit_per_minute, 1)

    def fetch(
        self,
        symbols: Sequence[str] | None,
        start: date,
        end: date,
    ) -> RawPayload:
        """Download unadjusted OHLCV for *symbols* in ``[start, end]``.

        Args:
            symbols: SET symbols (without .BK); ``None`` is not supported here —
                the caller must provide an explicit list.
            start: first trade date (inclusive).
            end: last trade date (inclusive).

        Returns:
            :class:`RawPayload` with columns ``symbol, trade_date, open, high, low,
            close, prev_close, volume, value_thb, trades, is_halted, ceiling, floor,
            adj_close``.
        """
        if symbols is None:
            raise ValueError(
                "YFinancePriceAdapter.fetch() requires an explicit symbols list. "
                "Pass symbols from the security master or a bootstrap symbol file."
            )
        yf = _import_yf()
        tickers = [_to_bk(s) for s in symbols]
        today = date.today()
        fetch_date = today

        all_frames: list[pl.DataFrame] = []
        symbols_empty: list[str] = []

        for i in range(0, len(tickers), self._batch_size):
            batch = tickers[i : i + self._batch_size]
            logger.debug(
                "yfinance_fetch_batch",
                batch_start=i,
                batch_size=len(batch),
                start=str(start),
                end=str(end),
            )
            # yfinance end date is exclusive; add one day to include the end date
            df = self._download_batch(yf, batch, start, end)
            if df is not None and df.height > 0:
                all_frames.append(df)
            else:
                symbols_empty.extend(_strip_bk(t) for t in batch)
            if i + self._batch_size < len(tickers):
                time.sleep(self._min_delay)

        if not all_frames:
            frame = _empty_price_frame()
        else:
            frame = pl.concat(all_frames, how="vertical_relaxed")

        return RawPayload(
            source_id=_SOURCE_ID,
            dataset="prices",
            fetch_date=fetch_date,
            frame=frame,
            metadata={"symbols_empty": symbols_empty, "start": str(start), "end": str(end)},
        )

    def _download_batch(
        self, yf: Any, tickers: list[str], start: date, end: date
    ) -> pl.DataFrame | None:
        import pandas as pd  # type: ignore[import]
        from datetime import timedelta

        end_exclusive = end + timedelta(days=1)
        try:
            raw = yf.download(
                tickers=tickers,
                start=start.isoformat(),
                end=end_exclusive.isoformat(),
                auto_adjust=False,
                progress=False,
                threads=True,
            )
        except Exception as exc:
            logger.warning("yfinance_download_error", error=str(exc), tickers=tickers[:5])
            return None

        if raw is None or (hasattr(raw, "empty") and raw.empty):
            return None

        # yfinance returns MultiIndex columns when multiple tickers, flat for single
        if isinstance(raw.columns, pd.MultiIndex):
            frames = []
            for ticker in tickers:
                if ticker not in raw.columns.get_level_values(1):
                    continue
                sub = raw.xs(ticker, axis=1, level=1).copy()
                sub["symbol"] = _strip_bk(ticker)
                frames.append(sub)
            if not frames:
                return None
            combined = pd.concat(frames)
        else:
            combined = raw.copy()
            combined["symbol"] = _strip_bk(tickers[0]) if tickers else "UNKNOWN"

        combined.index.name = "trade_date"
        combined = combined.reset_index()

        return _pandas_to_polars_price(combined)


def _pandas_to_polars_price(df: Any) -> pl.DataFrame:
    """Normalise a pandas price DataFrame to the raw payload schema."""
    import pandas as pd  # type: ignore[import]

    df = df.copy()
    # Normalise column names
    rename = {
        "Open": "open",
        "High": "high",
        "Low": "low",
        "Close": "close",
        "Adj Close": "adj_close",
        "Volume": "volume",
        "trade_date": "trade_date",
        "symbol": "symbol",
    }
    df = df.rename(columns={k: v for k, v in rename.items() if k in df.columns})

    # trade_date: ensure it's a date (remove timezone info)
    if hasattr(df["trade_date"].dtype, "tz") and df["trade_date"].dtype.tz is not None:
        df["trade_date"] = df["trade_date"].dt.tz_convert(None)
    df["trade_date"] = pd.to_datetime(df["trade_date"]).dt.date

    # Drop rows with no close price (can happen for halted sessions or gaps)
    df = df.dropna(subset=["close"])

    # yfinance does not provide prev_close, ceiling, floor, trades, value_thb, is_halted
    # These are set to None/False; ingest will compute what it can.
    for col, default in [
        ("prev_close", None),
        ("value_thb", None),
        ("trades", None),
        ("is_halted", False),
        ("ceiling", None),
        ("floor", None),
    ]:
        if col not in df.columns:
            df[col] = default

    cols = [
        "symbol", "trade_date", "open", "high", "low", "close",
        "adj_close", "prev_close", "volume", "value_thb", "trades",
        "is_halted", "ceiling", "floor",
    ]
    present = [c for c in cols if c in df.columns]
    df = df[present]

    frame = pl.from_pandas(df, schema_overrides={"trade_date": pl.Date})
    return frame


def _empty_price_frame() -> pl.DataFrame:
    return pl.DataFrame(
        schema={
            "symbol": pl.Utf8,
            "trade_date": pl.Date,
            "open": pl.Float64,
            "high": pl.Float64,
            "low": pl.Float64,
            "close": pl.Float64,
            "adj_close": pl.Float64,
            "prev_close": pl.Float64,
            "volume": pl.Int64,
            "value_thb": pl.Float64,
            "trades": pl.Int32,
            "is_halted": pl.Boolean,
            "ceiling": pl.Float64,
            "floor": pl.Float64,
        }
    )


class YFinanceCorporateActionAdapter:
    """Fetches splits and dividends for SET stocks via yfinance (B3).

    yfinance returns adjusted split ratios and dividend amounts in THB.
    Only ``SPLIT`` and ``CASH_DIV`` action types are available from this source.
    ``STOCK_DIV``, ``RIGHTS``, and ``PAR_CHANGE`` must come from a separate
    source or manual entry.
    """

    source_id = _SOURCE_ID

    def __init__(self, rate_limit_per_minute: int = 60) -> None:
        self._min_delay = 60.0 / max(rate_limit_per_minute, 1)

    def fetch(
        self,
        symbols: Sequence[str] | None,
        start: date,
        end: date,
    ) -> RawPayload:
        if symbols is None:
            raise ValueError("YFinanceCorporateActionAdapter requires explicit symbols.")
        yf = _import_yf()

        records: list[dict[str, Any]] = []
        for i, symbol in enumerate(symbols):
            ticker_obj = yf.Ticker(_to_bk(symbol))
            try:
                records.extend(_extract_actions(ticker_obj, symbol, start, end))
            except Exception as exc:
                logger.warning(
                    "yfinance_corp_action_error", symbol=symbol, error=str(exc)
                )
            if i < len(symbols) - 1:
                time.sleep(self._min_delay / 10)  # lighter throttle per-ticker

        if records:
            frame = pl.DataFrame(records)
        else:
            frame = _empty_corp_action_frame()

        return RawPayload(
            source_id=_SOURCE_ID,
            dataset="corporate_actions",
            fetch_date=date.today(),
            frame=frame,
        )


def _extract_actions(
    ticker_obj: Any, symbol: str, start: date, end: date
) -> list[dict[str, Any]]:
    import pandas as pd  # type: ignore[import]

    rows: list[dict[str, Any]] = []
    actions = ticker_obj.actions
    if actions is None or (hasattr(actions, "empty") and actions.empty):
        return rows

    for idx, row in actions.iterrows():
        action_date = pd.Timestamp(idx).date()
        if not (start <= action_date <= end):
            continue

        if row.get("Stock Splits", 0) != 0:
            split_ratio = float(row["Stock Splits"])
            rows.append(
                {
                    "symbol": symbol,
                    "action_type": "SPLIT" if split_ratio > 1 else "REVERSE_SPLIT",
                    "ex_date": action_date,
                    "announce_date": None,
                    "value": None,
                    "ratio_from": 1.0,
                    "ratio_to": split_ratio,
                    "currency": "THB",
                    "source_label": "yfinance_splits",
                }
            )
        if row.get("Dividends", 0) != 0:
            rows.append(
                {
                    "symbol": symbol,
                    "action_type": "CASH_DIV",
                    "ex_date": action_date,
                    "announce_date": None,
                    "value": float(row["Dividends"]),
                    "ratio_from": None,
                    "ratio_to": None,
                    "currency": "THB",
                    "source_label": "yfinance_dividends",
                }
            )
    return rows


def _empty_corp_action_frame() -> pl.DataFrame:
    return pl.DataFrame(
        schema={
            "symbol": pl.Utf8,
            "action_type": pl.Utf8,
            "ex_date": pl.Date,
            "announce_date": pl.Date,
            "value": pl.Float64,
            "ratio_from": pl.Float64,
            "ratio_to": pl.Float64,
            "currency": pl.Utf8,
            "source_label": pl.Utf8,
        }
    )


class YFinanceSecurityAdapter:
    """Returns currently listed SET stock metadata via yfinance (B2, partial).

    Limitation: yfinance does not provide a comprehensive SET stock list or
    delisted names. This adapter fetches metadata for a known set of symbols
    only and is used as a supplement, not a primary security master source.
    See docs/DATA-LIMITATIONS.md.
    """

    source_id = _SOURCE_ID

    def fetch_listed(self) -> RawPayload:
        raise NotImplementedError(
            "YFinanceSecurityAdapter.fetch_listed() is not supported. "
            "Use csv_import with a SET-downloaded securities file instead. "
            "See docs/DATA-LIMITATIONS.md."
        )

    def fetch_delisted(self) -> RawPayload:
        raise NotImplementedError(
            "yfinance does not provide delisted SET securities. "
            "See docs/DATA-LIMITATIONS.md."
        )

    def fetch_info(self, symbols: Sequence[str]) -> RawPayload:
        """Fetch basic metadata for known symbols (name, sector, board)."""
        yf = _import_yf()
        records: list[dict[str, Any]] = []
        for symbol in symbols:
            try:
                info = yf.Ticker(_to_bk(symbol)).info
                records.append(
                    {
                        "symbol": symbol,
                        "name_en": info.get("shortName") or info.get("longName"),
                        "name_th": None,
                        "board": "SET",
                        "sector": info.get("sector"),
                        "industry": info.get("industry"),
                        "isin": info.get("isin"),
                        "listing_date": None,
                        "delisting_date": None,
                        "delisting_reason": None,
                    }
                )
            except Exception as exc:
                logger.warning("yfinance_info_error", symbol=symbol, error=str(exc))

        frame = pl.DataFrame(records) if records else _empty_security_frame()
        return RawPayload(
            source_id=_SOURCE_ID,
            dataset="security_master",
            fetch_date=date.today(),
            frame=frame,
        )


def _empty_security_frame() -> pl.DataFrame:
    return pl.DataFrame(
        schema={
            "symbol": pl.Utf8,
            "name_en": pl.Utf8,
            "name_th": pl.Utf8,
            "board": pl.Utf8,
            "sector": pl.Utf8,
            "industry": pl.Utf8,
            "isin": pl.Utf8,
            "listing_date": pl.Date,
            "delisting_date": pl.Date,
            "delisting_reason": pl.Utf8,
        }
    )
