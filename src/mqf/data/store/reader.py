"""The single read path for research code: point-in-time queries.

Every method takes `as_of` and filters `knowledge_date <= as_of` — there is
no optional bypass, no `include_future` flag, no default of `today`.
Omitting `as_of` is a `TypeError`, enforced simply by giving it no default
(and checked statically by mypy via the `AsOfReader` protocol).

This is the component that makes PRD goal G1 real, so two enforcement
mechanisms outside this module exist: the import-linter contract (A1) that
blocks `features`/`backtest`/`strategy`/`validation`/`universe` from
importing `data.sources` or `data.ingest`, and a grep-based test
(`tests/unit/test_architecture_contracts.py`) that fails on any `fact_`
table reference or direct `duckdb.connect` call inside those packages.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Protocol

import duckdb
import polars as pl

from mqf.data.store.adjust import adjustment_factors, apply_adjustment
from mqf.data.store.schema import get_connection
from mqf.data.store.snapshot import compute_snapshot_hash
from mqf.logging import get_logger

logger = get_logger(__name__)

_PRICE_COLUMNS = ("open", "high", "low", "close", "prev_close", "ceiling", "floor")


class AsOfReader(Protocol):
    """The only read interface research code may use.

    Consumed by `features`, `backtest`, `strategy`, `validation`, `universe`.
    See docs/ARCHITECTURE.md §4.1.
    """

    def prices(
        self,
        symbols: Sequence[str] | None,
        start: date,
        end: date,
        as_of: date,
        adjusted: bool = True,
    ) -> pl.DataFrame: ...

    def fundamentals(
        self, symbols: Sequence[str], metrics: Sequence[str], as_of: date
    ) -> pl.DataFrame: ...

    def investor_flows(self, start: date, end: date, as_of: date) -> pl.DataFrame: ...

    def announcements(
        self, symbols: Sequence[str] | None, start: date, end: date, as_of: date
    ) -> pl.DataFrame: ...

    def security_master(self, as_of: date) -> pl.DataFrame: ...

    def index_membership(self, index_name: str, as_of: date) -> frozenset[str]: ...

    def trading_days(self, start: date, end: date) -> list[date]: ...

    def snapshot_hash(self) -> str: ...


class DuckDBAsOfReader:
    """DuckDB-backed implementation of `AsOfReader`. Read-only by default."""

    def __init__(self, store_path: Path, read_only: bool = True) -> None:
        self._store_path = store_path
        self._read_only = read_only
        self._factor_cache: dict[tuple[date, tuple[str, ...], bool], pl.DataFrame] = {}

    def _adjustment_factors(
        self,
        conn: duckdb.DuckDBPyConnection,
        symbols: Sequence[str],
        as_of: date,
        *,
        include_dividends: bool,
    ) -> pl.DataFrame:
        key = (as_of, tuple(sorted(symbols)), include_dividends)
        if key not in self._factor_cache:
            self._factor_cache[key] = adjustment_factors(
                conn, symbols, as_of, include_dividends=include_dividends
            )
        return self._factor_cache[key]

    def prices(
        self,
        symbols: Sequence[str] | None,
        start: date,
        end: date,
        as_of: date,
        adjusted: bool = True,
        *,
        dividend_adjusted: bool = True,
        adjust_volume: bool = True,
    ) -> pl.DataFrame:
        """Raw or adjusted OHLCV for `symbols` (all, if `None`) in `[start, end]` as of `as_of`."""
        with get_connection(self._store_path, read_only=self._read_only) as conn:
            if symbols is None:
                rows = conn.execute(
                    """
                    SELECT symbol, trade_date, open, high, low, close, prev_close,
                           volume, value_thb, trades, is_halted, ceiling, floor
                    FROM fact_price_eod
                    WHERE trade_date BETWEEN ? AND ? AND knowledge_date <= ?
                    ORDER BY symbol, trade_date
                    """,
                    [start, end, as_of],
                ).pl()
                resolved_symbols = rows["symbol"].unique().to_list() if rows.height > 0 else []
            else:
                placeholders = ", ".join("?" for _ in symbols)
                rows = conn.execute(
                    f"""
                    SELECT symbol, trade_date, open, high, low, close, prev_close,
                           volume, value_thb, trades, is_halted, ceiling, floor
                    FROM fact_price_eod
                    WHERE symbol IN ({placeholders})
                      AND trade_date BETWEEN ? AND ? AND knowledge_date <= ?
                    ORDER BY symbol, trade_date
                    """,  # noqa: S608
                    [*symbols, start, end, as_of],
                ).pl()
                resolved_symbols = list(symbols)

            # Normalize DuckDB DECIMAL -> Float64 unconditionally, so the
            # returned schema's dtypes don't depend on whether any adjustment
            # factor happened to apply (C2 requirement 4: dtypes are part of
            # the contract, not an accident of which rows were fetched).
            if rows.height > 0:
                cast_cols = [c for c in (*_PRICE_COLUMNS, "value_thb") if c in rows.columns]
                rows = rows.with_columns([pl.col(c).cast(pl.Float64) for c in cast_cols])

            logger.debug("prices_read", rows=rows.height, as_of=str(as_of), adjusted=adjusted)

            if not adjusted or rows.height == 0:
                return rows

            factors = self._adjustment_factors(
                conn, resolved_symbols, as_of, include_dividends=dividend_adjusted
            )
            return apply_adjustment(
                rows,
                factors,
                price_columns=list(_PRICE_COLUMNS),
                volume_column="volume" if adjust_volume else None,
            )

    def fundamentals(
        self, symbols: Sequence[str], metrics: Sequence[str], as_of: date
    ) -> pl.DataFrame:
        """Latest-known value per `(symbol, period_end, metric)` as of `as_of`.

        Resolves restatements: picks the row with the greatest `knowledge_date
        <= as_of` per period/metric, breaking ties on `restatement_seq`.
        """
        with get_connection(self._store_path, read_only=self._read_only) as conn:
            symbol_placeholders = ", ".join("?" for _ in symbols)
            metric_placeholders = ", ".join("?" for _ in metrics)
            df = conn.execute(
                f"""
                SELECT symbol, period_end, period_type, metric, value, unit,
                       restatement_seq, knowledge_date, knowledge_date_estimated
                FROM fact_fundamental
                WHERE symbol IN ({symbol_placeholders})
                  AND metric IN ({metric_placeholders})
                  AND knowledge_date <= ?
                QUALIFY row_number() OVER (
                    PARTITION BY symbol, period_end, period_type, metric
                    ORDER BY knowledge_date DESC, restatement_seq DESC
                ) = 1
                ORDER BY symbol, period_end, metric
                """,  # noqa: S608
                [*symbols, *metrics, as_of],
            ).pl()
        logger.debug("fundamentals_read", rows=df.height, as_of=str(as_of))
        return df

    def investor_flows(self, start: date, end: date, as_of: date) -> pl.DataFrame:
        with get_connection(self._store_path, read_only=self._read_only) as conn:
            df = conn.execute(
                """
                SELECT trade_date, investor_type, buy_value_thb, sell_value_thb,
                       net_value_thb, market
                FROM fact_investor_flow
                WHERE trade_date BETWEEN ? AND ? AND knowledge_date <= ?
                ORDER BY trade_date, investor_type
                """,
                [start, end, as_of],
            ).pl()
        logger.debug("investor_flows_read", rows=df.height, as_of=str(as_of))
        return df

    def announcements(
        self, symbols: Sequence[str] | None, start: date, end: date, as_of: date
    ) -> pl.DataFrame:
        with get_connection(self._store_path, read_only=self._read_only) as conn:
            if symbols is None:
                df = conn.execute(
                    """
                    SELECT announcement_id, symbol, published_at, category,
                           title_th, title_en, url, raw_text_path
                    FROM fact_announcement
                    WHERE published_at::DATE BETWEEN ? AND ? AND knowledge_date <= ?
                    ORDER BY published_at
                    """,
                    [start, end, as_of],
                ).pl()
            else:
                placeholders = ", ".join("?" for _ in symbols)
                df = conn.execute(
                    f"""
                    SELECT announcement_id, symbol, published_at, category,
                           title_th, title_en, url, raw_text_path
                    FROM fact_announcement
                    WHERE symbol IN ({placeholders})
                      AND published_at::DATE BETWEEN ? AND ? AND knowledge_date <= ?
                    ORDER BY published_at
                    """,  # noqa: S608
                    [*symbols, start, end, as_of],
                ).pl()
        logger.debug("announcements_read", rows=df.height, as_of=str(as_of))
        return df

    def security_master(self, as_of: date) -> pl.DataFrame:
        """Latest-known security master row per symbol as of `as_of` — includes delisted names."""
        with get_connection(self._store_path, read_only=self._read_only) as conn:
            df = conn.execute(
                """
                SELECT symbol, name_th, name_en, board, sector, industry,
                       listing_date, delisting_date, delisting_reason, par_value, isin
                FROM dim_security
                WHERE knowledge_date <= ?
                QUALIFY row_number() OVER (PARTITION BY symbol ORDER BY knowledge_date DESC) = 1
                ORDER BY symbol
                """,
                [as_of],
            ).pl()
        logger.debug("security_master_read", rows=df.height, as_of=str(as_of))
        return df

    def index_membership(self, index_name: str, as_of: date) -> frozenset[str]:
        """Symbols that were members of `index_name` on `as_of` (point-in-time, B8).

        A symbol is a member when `effective_from <= as_of` and either
        `effective_to IS NULL` (still a member) or `effective_to >= as_of`.
        Returns an empty set if `fact_index_membership` has no data for this
        index -- callers must not treat that as "no constraint" (see
        `mqf.universe.builder`, which is the only intended caller).
        """
        with get_connection(self._store_path, read_only=self._read_only) as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT symbol FROM fact_index_membership
                WHERE index_name = ? AND knowledge_date <= ?
                  AND effective_from <= ?
                  AND (effective_to IS NULL OR effective_to >= ?)
                """,
                [index_name, as_of, as_of, as_of],
            ).fetchall()
        return frozenset(r[0] for r in rows)

    def trading_days(self, start: date, end: date) -> list[date]:
        """From `dim_trading_calendar` — never inferred from price-data presence."""
        with get_connection(self._store_path, read_only=self._read_only) as conn:
            rows = conn.execute(
                """
                SELECT calendar_date FROM dim_trading_calendar
                WHERE calendar_date BETWEEN ? AND ? AND is_trading_day
                ORDER BY calendar_date
                """,
                [start, end],
            ).fetchall()
        return [r[0] for r in rows]

    def snapshot_hash(self) -> str:
        with get_connection(self._store_path, read_only=True) as conn:
            return compute_snapshot_hash(conn).snapshot_hash
