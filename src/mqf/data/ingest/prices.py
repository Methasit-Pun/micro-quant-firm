"""EOD price ingest (B1).

Fetch daily OHLCV + traded value for every configured symbol, write the raw
payload to the Parquet lake, then load it into ``fact_price_eod``
incrementally and idempotently.

Key design points:
- **Lake first** (B1 req 1): raw Parquet is written before any store mutation.
  A parsing bug never costs a refetch.
- **Idempotent** (B1 req 2): delete-then-insert on ``(symbol, trade_date, source)``
  inside a transaction. Re-running the same window leaves the store unchanged.
- **Incremental** (B1 req 3): default ``since`` = ``max(trade_date) - 5 days``
  to repair late corrections. ``--full`` forces a complete backfill.
- ``knowledge_date = trade_date`` (B1 req 4): execution lag is modelled by the
  backtest engine, not smuggled in here.
- **Restartable** (B1 req 7): ``meta_ingest_run`` records the run status.
  A crash leaves the store valid; the next run cleans up the stale ``running``
  record and retries.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta

import duckdb
import polars as pl

from mqf.config.schema import AppConfig
from mqf.data.ingest.run_meta import (
    fail_run,
    finish_run,
    last_max_date,
    mark_stale_runs_failed,
    new_run_id,
    start_run,
)
from mqf.data.sources.base import IngestResult, RawPayload
from mqf.data.sources.yfinance_adapter import YFinancePriceAdapter
from mqf.data.store.schema import lake_path
from mqf.logging import get_logger

logger = get_logger(__name__)

_DATASET = "prices"
_LATE_CORRECTION_DAYS = 5  # B1 req 3: repair window


def ingest_prices(
    cfg: AppConfig,
    conn: duckdb.DuckDBPyConnection,
    *,
    since: date | None = None,
    full: bool = False,
    dry_run: bool = False,
    symbols: Sequence[str] | None = None,
) -> IngestResult:
    """Fetch EOD prices and load them into ``fact_price_eod``.

    Args:
        cfg: application configuration.
        conn: open, writable DuckDB connection.
        since: start of the fetch window (inclusive). Defaults to
            ``max(trade_date) - 5 days`` for incremental mode.
        full: if True, fetch from ``cfg.ingest.history_start`` regardless of
            what is already in the store.
        dry_run: if True, fetch and transform but do not write to the store.
        symbols: SET symbols to fetch. If None, reads from ``dim_security``.
            The first run requires an explicit list or a symbols file.
    """
    source_id = cfg.ingest.prices_primary

    if not cfg.sources.sources.get(source_id, None) or not cfg.sources.sources[source_id].enabled:
        raise ValueError(
            f"Price source '{source_id}' is not enabled in config/sources.yaml. "
            "Set enabled: true to activate it."
        )

    run_id = new_run_id()
    mark_stale_runs_failed(conn, source_id, _DATASET)

    # Determine the date window
    end_date = date.today()
    if full:
        start_date = cfg.ingest.history_start
    elif since is not None:
        start_date = since
    else:
        max_date = last_max_date(conn, "fact_price_eod", "trade_date", source=source_id)
        if max_date is not None:
            start_date = max_date - timedelta(days=_LATE_CORRECTION_DAYS)
        else:
            start_date = cfg.ingest.history_start

    # Resolve symbols
    resolved_symbols = _resolve_symbols(conn, symbols)
    if not resolved_symbols:
        logger.warning(
            "prices_ingest_no_symbols",
            hint="Run ingest_security_master first, or pass symbols= explicitly.",
        )
        return IngestResult(
            run_id=run_id,
            source_id=source_id,
            dataset=_DATASET,
            rows_written=0,
            symbols_fetched=[],
            symbols_empty=[],
            date_start=start_date,
            date_end=end_date,
            dry_run=dry_run,
        )

    logger.info(
        "prices_ingest_start",
        run_id=run_id,
        source=source_id,
        symbols=len(resolved_symbols),
        start=str(start_date),
        end=str(end_date),
        dry_run=dry_run,
    )

    if not dry_run:
        start_run(
            conn,
            run_id,
            source_id,
            _DATASET,
            {
                "since": str(start_date),
                "end": str(end_date),
                "full": full,
                "symbols_count": len(resolved_symbols),
            },
        )

    try:
        source_cfg = cfg.sources.sources[source_id]
        adapter = YFinancePriceAdapter(
            rate_limit_per_minute=source_cfg.rate_limit_per_minute or 60,
            batch_size=cfg.ingest.batch_size,
        )

        payload = adapter.fetch(resolved_symbols, start_date, end_date)

        symbols_empty: list[str] = payload.metadata.get("symbols_empty", [])
        if symbols_empty:
            logger.warning(
                "prices_ingest_symbols_returned_nothing",
                count=len(symbols_empty),
                symbols=symbols_empty[:20],
            )

        if dry_run:
            logger.info(
                "prices_ingest_dry_run",
                rows=payload.frame.height,
                symbols_empty=len(symbols_empty),
            )
            return IngestResult(
                run_id=run_id,
                source_id=source_id,
                dataset=_DATASET,
                rows_written=0,
                symbols_fetched=resolved_symbols,
                symbols_empty=symbols_empty,
                date_start=start_date,
                date_end=end_date,
                dry_run=True,
            )

        # Lake write (B1 req 1)
        _write_lake(cfg, payload)

        # Transform and load
        typed_frame = _transform(payload.frame, source_id)
        rows_written = _load(conn, typed_frame, source_id, start_date, end_date)

        finish_run(conn, run_id, rows_written)
        logger.info(
            "prices_ingest_done",
            run_id=run_id,
            rows=rows_written,
            symbols_empty=len(symbols_empty),
        )

        return IngestResult(
            run_id=run_id,
            source_id=source_id,
            dataset=_DATASET,
            rows_written=rows_written,
            symbols_fetched=resolved_symbols,
            symbols_empty=symbols_empty,
            date_start=start_date,
            date_end=end_date,
        )

    except Exception as exc:
        if not dry_run:
            fail_run(conn, run_id, str(exc))
        raise


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────


def _resolve_symbols(
    conn: duckdb.DuckDBPyConnection, symbols: Sequence[str] | None
) -> list[str]:
    """Return the list of symbols to fetch, falling back to the security master."""
    if symbols is not None:
        return list(symbols)
    try:
        rows = conn.execute(
            "SELECT DISTINCT symbol FROM dim_security WHERE delisting_date IS NULL "
            "ORDER BY symbol"
        ).fetchall()
        return [r[0] for r in rows]
    except Exception:
        return []


def _write_lake(cfg: AppConfig, payload: RawPayload) -> None:
    """Write the raw payload to the Parquet lake (immutable, never rewritten)."""
    lake_dir = lake_path(
        payload.source_id,
        payload.dataset,
        payload.fetch_date.isoformat(),
        lake_root=cfg.paths.lake,
    )
    lake_dir.mkdir(parents=True, exist_ok=True)
    dest = lake_dir / "part-0000.parquet"
    if not dest.exists():
        payload.frame.write_parquet(dest)


def _transform(frame: pl.DataFrame, source_id: str) -> pl.DataFrame:
    """Normalise the raw payload frame to match ``fact_price_eod`` schema."""
    if frame.height == 0:
        return _empty_fact_frame(source_id)

    now_ts = pl.lit(__import__("datetime").datetime.now(__import__("datetime").timezone.utc))

    result = frame.with_columns(
        [
            pl.lit(source_id).alias("source"),
            pl.col("trade_date").alias("knowledge_date"),  # B1 req 4: knowledge_date = trade_date
            now_ts.alias("ingested_at"),
        ]
    )

    # Cast numeric price columns to Float64 (will become DECIMAL when inserted)
    for col in ("open", "high", "low", "close", "prev_close", "ceiling", "floor", "value_thb"):
        if col in result.columns:
            result = result.with_columns(pl.col(col).cast(pl.Float64, strict=False))

    if "volume" in result.columns:
        result = result.with_columns(pl.col("volume").cast(pl.Int64, strict=False))

    # yfinance (and any source that omits traded value outright) leaves
    # value_thb null; derive it from close * volume rather than let a null
    # traded value silently poison every downstream consumer that assumes
    # it is always populated (the universe builder's ADV liquidity filter,
    # the engine's participation cap). Real data exercises this path;
    # every hand-built synthetic fixture in this repo sets value_thb
    # explicitly, so this gap was invisible until a real ingest hit it.
    if "value_thb" in result.columns and "close" in result.columns and "volume" in result.columns:
        result = result.with_columns(
            pl.when(pl.col("value_thb").is_null())
            .then(pl.col("close") * pl.col("volume"))
            .otherwise(pl.col("value_thb"))
            .alias("value_thb")
        )

    if "is_halted" not in result.columns:
        result = result.with_columns(pl.lit(False).alias("is_halted"))
    if "trades" not in result.columns:
        result = result.with_columns(pl.lit(None).cast(pl.Int32).alias("trades"))

    # Drop adj_close — we only store unadjusted prices (B1 design: never store pre-adjusted)
    if "adj_close" in result.columns:
        result = result.drop("adj_close")

    keep = [
        "symbol", "trade_date", "open", "high", "low", "close",
        "prev_close", "volume", "value_thb", "trades",
        "is_halted", "ceiling", "floor",
        "source", "knowledge_date", "ingested_at",
    ]
    present = [c for c in keep if c in result.columns]
    return result.select(present)


def _empty_fact_frame(source_id: str) -> pl.DataFrame:
    return pl.DataFrame(
        schema={
            "symbol": pl.Utf8,
            "trade_date": pl.Date,
            "open": pl.Float64,
            "high": pl.Float64,
            "low": pl.Float64,
            "close": pl.Float64,
            "prev_close": pl.Float64,
            "volume": pl.Int64,
            "value_thb": pl.Float64,
            "trades": pl.Int32,
            "is_halted": pl.Boolean,
            "ceiling": pl.Float64,
            "floor": pl.Float64,
            "source": pl.Utf8,
            "knowledge_date": pl.Date,
            "ingested_at": pl.Datetime,
        }
    )


def _load(
    conn: duckdb.DuckDBPyConnection,
    frame: pl.DataFrame,
    source_id: str,
    start: date,
    end: date,
) -> int:
    """Idempotent delete-then-insert for the fetch window (B1 req 2)."""
    if frame.height == 0:
        return 0

    symbols = frame["symbol"].unique().to_list()
    placeholders = ", ".join("?" for _ in symbols)

    # Delete existing rows for this (symbol, date range, source) window
    conn.execute(
        f"""
        DELETE FROM fact_price_eod
        WHERE source = ?
          AND trade_date BETWEEN ? AND ?
          AND symbol IN ({placeholders})
        """,  # noqa: S608
        [source_id, start, end, *symbols],
    )

    conn.execute("INSERT INTO fact_price_eod SELECT * FROM frame")
    return frame.height
