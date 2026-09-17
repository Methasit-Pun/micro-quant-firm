"""Investor-type flow ingest (B4).

Populates ``fact_investor_flow`` from SET daily buy/sell data.

Primary source: **CSV import** from the SET website or broker reports.
Place CSV files in ``data/raw/csv_import/investor_flow/`` and run this
ingest. See ``docs/DATA-LIMITATIONS.md`` for the data coverage note.

``knowledge_date = trade_date`` for flow data (same convention as prices).

Action types loaded: FOREIGN, INSTITUTION, PROP, RETAIL.

Idempotent on ``(trade_date, investor_type, market)``; re-running the
same window replaces rows with the latest file.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import cast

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
from mqf.data.sources.csv_flow_adapter import CSVFlowAdapter
from mqf.data.store.schema import lake_path
from mqf.logging import get_logger

logger = get_logger(__name__)

_SOURCE_ID = "csv_import"
_DATASET = "investor_flow"
_LATE_CORRECTION_DAYS = 5


def ingest_flows(
    cfg: AppConfig,
    conn: duckdb.DuckDBPyConnection,
    *,
    since: date | None = None,
    full: bool = False,
    dry_run: bool = False,
    csv_path: Path | None = None,
    value_unit: str = "thb",
    market: str = "SET",
) -> IngestResult:
    """Load investor-type flow data from CSV into ``fact_investor_flow``.

    Args:
        cfg: application configuration.
        conn: open, writable DuckDB connection.
        since: start of the load window. Defaults to
            ``max(trade_date) - 5 days`` for incremental mode.
        full: if True, load from ``cfg.ingest.history_start``.
        dry_run: if True, parse but do not write.
        csv_path: explicit path to a CSV file. If None, the adapter
            searches ``data/raw/csv_import/investor_flow/``.
        value_unit: ``"thb"`` or ``"million"`` — unit of the values in
            the CSV. Pass ``"million"`` for files that report in millions of
            THB (common in SET data releases).
        market: market label to attach to all rows (default ``"SET"``).
    """
    run_id = new_run_id()
    mark_stale_runs_failed(conn, _SOURCE_ID, _DATASET)

    end_date = date.today()
    if full:
        start_date = cfg.ingest.history_start
    elif since is not None:
        start_date = since
    else:
        max_date = last_max_date(conn, "fact_investor_flow", "trade_date")
        if max_date is not None:
            start_date = max_date - timedelta(days=_LATE_CORRECTION_DAYS)
        else:
            start_date = cfg.ingest.history_start

    logger.info(
        "flows_ingest_start",
        run_id=run_id,
        start=str(start_date),
        end=str(end_date),
        dry_run=dry_run,
    )

    if not dry_run:
        start_run(
            conn,
            run_id,
            _SOURCE_ID,
            _DATASET,
            {
                "since": str(start_date),
                "end": str(end_date),
                "full": full,
                "value_unit": value_unit,
                "market": market,
            },
        )

    try:
        adapter = CSVFlowAdapter(value_unit=value_unit, market=market)
        payload = adapter.fetch(start_date, end_date, csv_path=csv_path)

        if payload.frame.height == 0:
            logger.warning(
                "flows_ingest_no_data",
                hint=(
                    "No investor flow data found. Download from "
                    "https://www.set.or.th/en/market/statistics/investor-type "
                    "and place in data/raw/csv_import/investor_flow/"
                ),
            )
            if not dry_run:
                finish_run(conn, run_id, 0)
            return IngestResult(
                run_id=run_id,
                source_id=_SOURCE_ID,
                dataset=_DATASET,
                rows_written=0,
                symbols_fetched=[],
                symbols_empty=[],
                date_start=start_date,
                date_end=end_date,
                dry_run=dry_run,
            )

        typed_frame = _transform(payload.frame)

        _check_net_consistency(typed_frame)

        if dry_run:
            logger.info("flows_dry_run", rows=typed_frame.height)
            return IngestResult(
                run_id=run_id,
                source_id=_SOURCE_ID,
                dataset=_DATASET,
                rows_written=0,
                symbols_fetched=[],
                symbols_empty=[],
                date_start=start_date,
                date_end=end_date,
                dry_run=True,
            )

        _write_lake(cfg, payload)

        rows_written = _load(conn, typed_frame, start_date, end_date, market)

        finish_run(conn, run_id, rows_written)
        logger.info("flows_ingest_done", run_id=run_id, rows=rows_written)

        return IngestResult(
            run_id=run_id,
            source_id=_SOURCE_ID,
            dataset=_DATASET,
            rows_written=rows_written,
            symbols_fetched=[],
            symbols_empty=[],
            date_start=start_date,
            date_end=end_date,
        )

    except Exception as exc:
        if not dry_run:
            fail_run(conn, run_id, str(exc))
        raise


def ingest_flows_from_frame(
    frame: pl.DataFrame,
    conn: duckdb.DuckDBPyConnection,
    market: str = "SET",
) -> int:
    """Load a pre-built investor flow frame into ``fact_investor_flow``.

    Used by tests. Returns the number of rows written.
    """
    typed = _transform(frame)
    if typed.height == 0:
        return 0
    start = cast(date, typed["trade_date"].min())
    end = cast(date, typed["trade_date"].max())
    return _load(conn, typed, start, end, market)


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────


def _transform(frame: pl.DataFrame) -> pl.DataFrame:
    """Normalise raw flow frame to match ``fact_investor_flow`` schema."""
    now = datetime.now(UTC)

    result = frame.with_columns(
        [
            pl.col("trade_date").alias("knowledge_date"),
            pl.lit(now).alias("ingested_at"),
        ]
    )

    for col in ("buy_value_thb", "sell_value_thb", "net_value_thb"):
        result = result.with_columns(pl.col(col).cast(pl.Float64, strict=False))

    if "market" not in result.columns:
        result = result.with_columns(pl.lit("SET").alias("market"))

    if "source_label" not in result.columns:
        result = result.with_columns(pl.lit(None).cast(pl.Utf8).alias("source_label"))

    keep = [
        "trade_date", "investor_type", "buy_value_thb", "sell_value_thb",
        "net_value_thb", "market", "source_label", "knowledge_date", "ingested_at",
    ]
    present = [c for c in keep if c in result.columns]
    return result.select(present)


def _check_net_consistency(frame: pl.DataFrame) -> None:
    """Warn if net_value_thb deviates significantly from buy - sell (> 1 THB error)."""
    if frame.height == 0:
        return
    try:
        implied_net = frame["buy_value_thb"] - frame["sell_value_thb"]
        delta = (frame["net_value_thb"] - implied_net).abs()
        bad = delta.filter(delta > 1.0)
        if bad.len() > 0:
            logger.warning(
                "flow_net_inconsistency",
                count=bad.len(),
                max_delta=float(cast(float, bad.max())),
                detail="net_value_thb differs from buy-sell by >1 THB; check unit conversion",
            )
    except Exception:
        pass


def _load(
    conn: duckdb.DuckDBPyConnection,
    frame: pl.DataFrame,
    start: date,
    end: date,
    market: str,
) -> int:
    """Idempotent delete-then-insert for the trade_date window (B4 requirement 1)."""
    if frame.height == 0:
        return 0

    conn.execute(
        """
        DELETE FROM fact_investor_flow
        WHERE market = ?
          AND trade_date BETWEEN ? AND ?
        """,
        [market, start, end],
    )

    conn.execute("INSERT INTO fact_investor_flow SELECT * FROM frame")
    return frame.height


def _write_lake(cfg: AppConfig, payload: RawPayload) -> None:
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
