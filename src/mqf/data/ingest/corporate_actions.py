"""Corporate action ingest (B3).

Populates ``fact_corporate_action`` with splits, dividends, and other
adjusting events.

Primary source: **yfinance** (``CASH_DIV``, ``SPLIT``, ``REVERSE_SPLIT``).
``STOCK_DIV``, ``RIGHTS``, and ``PAR_CHANGE`` are not available from free
sources and must be loaded via a supplemental CSV path.

``knowledge_date`` rule (B3 requirement 3):
  - When ``announce_date`` is known: ``knowledge_date = announce_date``.
  - When ``announce_date`` is missing (yfinance does not provide it):
    ``knowledge_date = ex_date`` and ``knowledge_date_estimated = TRUE``.

Idempotent on ``(symbol, action_type, ex_date)``. Re-running the same
window replaces existing rows with newer data.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime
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
from mqf.data.sources.yfinance_adapter import YFinanceCorporateActionAdapter
from mqf.data.store.schema import lake_path
from mqf.logging import get_logger

logger = get_logger(__name__)

_DATASET = "corporate_actions"
_LATE_CORRECTION_DAYS = 30  # corporate actions can be restated up to a month later

_VALID_ACTION_TYPES = frozenset(
    {"CASH_DIV", "STOCK_DIV", "SPLIT", "REVERSE_SPLIT", "RIGHTS", "PAR_CHANGE"}
)


def ingest_corporate_actions(
    cfg: AppConfig,
    conn: duckdb.DuckDBPyConnection,
    *,
    since: date | None = None,
    full: bool = False,
    dry_run: bool = False,
    symbols: Sequence[str] | None = None,
    supplemental_csv: Path | None = None,
) -> IngestResult:
    """Fetch corporate actions and load them into ``fact_corporate_action``.

    Args:
        cfg: application configuration.
        conn: open, writable DuckDB connection.
        since: start of the fetch window (inclusive). Defaults to
            ``max(ex_date) - 30 days`` for incremental mode.
        full: if True, fetch from ``cfg.ingest.history_start``.
        dry_run: if True, fetch and transform but do not write.
        symbols: SET symbols to fetch. Falls back to active symbols from
            ``dim_security``.
        supplemental_csv: path to a CSV file with additional corporate action
            rows (for STOCK_DIV, RIGHTS, PAR_CHANGE that yfinance omits).
    """
    source_id = cfg.ingest.corporate_actions_primary

    if not cfg.sources.sources.get(source_id) or not cfg.sources.sources[source_id].enabled:
        raise ValueError(
            f"Corporate action source '{source_id}' is not enabled in config/sources.yaml."
        )

    run_id = new_run_id()
    mark_stale_runs_failed(conn, source_id, _DATASET)

    end_date = date.today()
    if full:
        start_date = cfg.ingest.history_start
    elif since is not None:
        start_date = since
    else:
        max_date = last_max_date(conn, "fact_corporate_action", "ex_date")
        if max_date is not None:
            from datetime import timedelta
            start_date = max_date - timedelta(days=_LATE_CORRECTION_DAYS)
        else:
            start_date = cfg.ingest.history_start

    resolved_symbols = _resolve_symbols(conn, symbols)
    if not resolved_symbols:
        logger.warning(
            "corp_actions_ingest_no_symbols",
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
        "corp_actions_ingest_start",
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
        adapter = YFinanceCorporateActionAdapter(
            rate_limit_per_minute=source_cfg.rate_limit_per_minute or 60,
        )

        payload = adapter.fetch(resolved_symbols, start_date, end_date)
        frame = payload.frame

        # Merge supplemental CSV if provided
        if supplemental_csv is not None:
            frame = _merge_supplemental_csv(frame, supplemental_csv, start_date, end_date)

        typed_frame = _transform(frame, source_id)

        symbols_fetched = (
            typed_frame["symbol"].unique().to_list() if typed_frame.height > 0 else []
        )

        if dry_run:
            logger.info(
                "corp_actions_dry_run",
                rows=typed_frame.height,
                action_types=typed_frame["action_type"].unique().to_list()
                if typed_frame.height > 0
                else [],
            )
            return IngestResult(
                run_id=run_id,
                source_id=source_id,
                dataset=_DATASET,
                rows_written=0,
                symbols_fetched=symbols_fetched,
                symbols_empty=[],
                date_start=start_date,
                date_end=end_date,
                dry_run=True,
            )

        _write_lake(cfg, payload)

        rows_written = _load(conn, typed_frame, start_date, end_date)

        finish_run(conn, run_id, rows_written)
        logger.info(
            "corp_actions_ingest_done",
            run_id=run_id,
            rows=rows_written,
        )

        return IngestResult(
            run_id=run_id,
            source_id=source_id,
            dataset=_DATASET,
            rows_written=rows_written,
            symbols_fetched=symbols_fetched,
            symbols_empty=[],
            date_start=start_date,
            date_end=end_date,
        )

    except Exception as exc:
        if not dry_run:
            fail_run(conn, run_id, str(exc))
        raise


def ingest_corporate_actions_from_frame(
    frame: pl.DataFrame,
    conn: duckdb.DuckDBPyConnection,
    source_id: str = "manual",
) -> int:
    """Load a pre-built corporate action frame into ``fact_corporate_action``.

    Used by tests and bootstrap scripts. Returns rows written.
    """
    typed = _transform(frame, source_id)
    if typed.height == 0:
        return 0
    start = cast(date, typed["ex_date"].min())
    end = cast(date, typed["ex_date"].max())
    return _load(conn, typed, start, end)


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────


def _resolve_symbols(
    conn: duckdb.DuckDBPyConnection, symbols: Sequence[str] | None
) -> list[str]:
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


def _merge_supplemental_csv(
    frame: pl.DataFrame,
    csv_path: Path,
    start: date,
    end: date,
) -> pl.DataFrame:
    """Parse a supplemental corporate action CSV and merge it with the yfinance data.

    The CSV must have columns: symbol, action_type, ex_date. Optional columns
    match the ``fact_corporate_action`` schema. Rows outside [start, end] are
    filtered out.
    """
    try:
        supp = pl.read_csv(csv_path, infer_schema_length=500)
        rename = {c: c.strip().lower().replace(" ", "_") for c in supp.columns}
        supp = supp.rename(rename)

        required = {"symbol", "action_type", "ex_date"}
        missing = required - set(supp.columns)
        if missing:
            logger.warning(
                "supplemental_csv_missing_columns", missing=list(missing), path=str(csv_path)
            )
            return frame

        if "ex_date" in supp.columns:
            supp = supp.with_columns(
                pl.col("ex_date").cast(pl.Utf8).str.to_date(strict=False)
            )

        supp = supp.filter(
            (pl.col("ex_date") >= pl.lit(start)) & (pl.col("ex_date") <= pl.lit(end))
        )

        unknown = set(supp["action_type"].drop_nulls().to_list()) - _VALID_ACTION_TYPES
        for atype in unknown:
            logger.warning("supplemental_csv_unknown_action_type", action_type=atype)

        return pl.concat([frame, supp], how="diagonal_relaxed")

    except Exception as exc:
        logger.warning(
            "supplemental_csv_load_failed", path=str(csv_path), error=str(exc)
        )
        return frame


def _transform(frame: pl.DataFrame, source_id: str) -> pl.DataFrame:
    """Normalise raw corporate action frame to match ``fact_corporate_action`` schema."""
    if frame.height == 0:
        return _empty_fact_frame()

    now = datetime.now(UTC)

    result = frame.with_columns(
        [
            pl.lit(source_id).alias("source"),
            pl.lit(now).alias("ingested_at"),
        ]
    )

    # knowledge_date = announce_date when known; else ex_date (B3 requirement 3)
    if "announce_date" in result.columns:
        result = result.with_columns(
            pl.col("announce_date").cast(pl.Date, strict=False)
        )
        result = result.with_columns(
            pl.when(pl.col("announce_date").is_not_null())
            .then(pl.col("announce_date"))
            .otherwise(pl.col("ex_date"))
            .alias("knowledge_date"),
            pl.col("announce_date").is_null().alias("knowledge_date_estimated"),
        )
    else:
        result = result.with_columns(
            [
                pl.lit(None).cast(pl.Date).alias("announce_date"),
                pl.col("ex_date").alias("knowledge_date"),
                pl.lit(True).alias("knowledge_date_estimated"),
            ]
        )

    # Ensure optional date/value columns exist
    for col in ("record_date", "pay_date"):
        if col not in result.columns:
            result = result.with_columns(pl.lit(None).cast(pl.Date).alias(col))
        else:
            result = result.with_columns(pl.col(col).cast(pl.Date, strict=False))

    for col in ("value", "ratio_from", "ratio_to"):
        if col not in result.columns:
            result = result.with_columns(pl.lit(None).cast(pl.Float64).alias(col))
        else:
            result = result.with_columns(pl.col(col).cast(pl.Float64, strict=False))

    if "currency" not in result.columns:
        result = result.with_columns(pl.lit("THB").alias("currency"))

    # Cast ex_date
    result = result.with_columns(pl.col("ex_date").cast(pl.Date, strict=False))

    keep = [
        "symbol", "action_type", "announce_date", "ex_date",
        "record_date", "pay_date", "value", "ratio_from", "ratio_to",
        "currency", "knowledge_date_estimated", "source",
        "knowledge_date", "ingested_at",
    ]
    present = [c for c in keep if c in result.columns]
    return result.select(present)


def _empty_fact_frame() -> pl.DataFrame:
    return pl.DataFrame(
        schema={
            "symbol": pl.Utf8,
            "action_type": pl.Utf8,
            "announce_date": pl.Date,
            "ex_date": pl.Date,
            "record_date": pl.Date,
            "pay_date": pl.Date,
            "value": pl.Float64,
            "ratio_from": pl.Float64,
            "ratio_to": pl.Float64,
            "currency": pl.Utf8,
            "knowledge_date_estimated": pl.Boolean,
            "source": pl.Utf8,
            "knowledge_date": pl.Date,
            "ingested_at": pl.Datetime,
        }
    )


def _load(
    conn: duckdb.DuckDBPyConnection,
    frame: pl.DataFrame,
    start: date,
    end: date,
) -> int:
    """Idempotent delete-then-insert for the ex_date window (B3 idempotency)."""
    if frame.height == 0:
        return 0

    symbols = frame["symbol"].unique().to_list()
    placeholders = ", ".join("?" for _ in symbols)

    conn.execute(
        f"""
        DELETE FROM fact_corporate_action
        WHERE ex_date BETWEEN ? AND ?
          AND symbol IN ({placeholders})
        """,  # noqa: S608
        [start, end, *symbols],
    )

    conn.execute("INSERT INTO fact_corporate_action SELECT * FROM frame")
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
