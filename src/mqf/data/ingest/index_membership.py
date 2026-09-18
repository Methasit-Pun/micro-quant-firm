"""Index membership ingest (B8).

Populates ``fact_index_membership`` with the point-in-time constituent
history of named indices (e.g. SET50, SET100). This exists specifically to
support restricting a universe to index constituents as a survivorship-bias
mitigation (PRD open question Q2, docs/DATA-LIMITATIONS.md §1): index
constituent history is a verifiable, bounded population, unlike "every stock
ever listed on SET", so it sidesteps the missing-delisted-name gap in the
free price/security-master sources without requiring a paid subscription.

Primary path: **CSV import**, same pattern as B2's security master. No free
automated source provides historical index constituent membership, so the
operator supplies a CSV (e.g. built from SET's published quarterly
rebalancing announcements) and places it in
``data/raw/csv_import/index_membership/``.

This module only builds the ingest and read path. It does not, by itself,
supply real SET50/SET100 history -- until the operator loads a real CSV,
``fact_index_membership`` is empty and any universe preset with
``index_member`` set will (correctly, per C4's "reject rather than silently
include" discipline) exclude everything.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import duckdb
import polars as pl

from mqf.config.schema import AppConfig
from mqf.data.ingest.run_meta import (
    fail_run,
    finish_run,
    mark_stale_runs_failed,
    new_run_id,
    start_run,
)
from mqf.data.sources.base import IngestResult, RawPayload
from mqf.data.store.schema import lake_path
from mqf.logging import get_logger

logger = get_logger(__name__)

_SOURCE_ID = "csv_import"
_DATASET = "index_membership"

_REQUIRED_CSV_COLS = {"index_name", "symbol", "effective_from"}
_OPTIONAL_CSV_COLS = {"effective_to"}


def ingest_index_membership(
    cfg: AppConfig,
    conn: duckdb.DuckDBPyConnection,
    *,
    csv_path: Path | None = None,
    dry_run: bool = False,
    knowledge_date: date | None = None,
) -> IngestResult:
    """Load an index-membership CSV into ``fact_index_membership``.

    Args:
        cfg: application configuration.
        conn: open, writable DuckDB connection.
        csv_path: path to the CSV file. If None, searches
            ``data/raw/csv_import/index_membership/`` for the newest CSV.
        dry_run: if True, parse but do not write.
        knowledge_date: the date this data was known; defaults to today.
    """
    run_id = new_run_id()
    mark_stale_runs_failed(conn, _SOURCE_ID, _DATASET)
    kd = knowledge_date or date.today()

    path = csv_path or _find_latest_csv(cfg)
    if path is None:
        logger.warning(
            "index_membership_no_csv_found",
            hint=(
                "No automated source provides index constituent history. Build a CSV "
                "from SET's published rebalancing announcements and place it in "
                "data/raw/csv_import/index_membership/. Until then, any universe preset "
                "with index_member set will exclude every symbol."
            ),
        )
        return IngestResult(
            run_id=run_id, source_id=_SOURCE_ID, dataset=_DATASET, rows_written=0,
            symbols_fetched=[], symbols_empty=[], date_start=None, date_end=None, dry_run=dry_run,
        )

    logger.info("index_membership_ingest_start", run_id=run_id, csv=str(path), kd=str(kd))

    if not dry_run:
        start_run(conn, run_id, _SOURCE_ID, _DATASET, {"csv": str(path), "knowledge_date": str(kd)})

    try:
        payload = _load_csv(path, kd)
        symbols_loaded = payload.frame["symbol"].to_list() if payload.frame.height > 0 else []

        if dry_run:
            logger.info("index_membership_dry_run", rows=payload.frame.height)
            return IngestResult(
                run_id=run_id, source_id=_SOURCE_ID, dataset=_DATASET, rows_written=0,
                symbols_fetched=symbols_loaded, symbols_empty=[], date_start=kd, date_end=kd,
                dry_run=True,
            )

        _write_lake(cfg, payload)
        rows_written = _load(conn, payload.frame)
        finish_run(conn, run_id, rows_written)
        logger.info("index_membership_ingest_done", run_id=run_id, rows=rows_written)

        return IngestResult(
            run_id=run_id, source_id=_SOURCE_ID, dataset=_DATASET, rows_written=rows_written,
            symbols_fetched=symbols_loaded, symbols_empty=[], date_start=kd, date_end=kd,
        )
    except Exception as exc:
        if not dry_run:
            fail_run(conn, run_id, str(exc))
        raise


def ingest_index_membership_from_frame(
    frame: pl.DataFrame,
    conn: duckdb.DuckDBPyConnection,
    *,
    knowledge_date: date | None = None,
) -> int:
    """Load a pre-built index-membership frame. Used by tests and bootstrap scripts."""
    kd = knowledge_date or date.today()
    typed = _transform_frame(frame, kd)
    return _load(conn, typed)


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────


def _find_latest_csv(cfg: AppConfig) -> Path | None:
    search_dir = cfg.paths.lake / _SOURCE_ID / _DATASET
    if not search_dir.exists():
        return None
    csvs = sorted(search_dir.rglob("*.csv"))
    return csvs[-1] if csvs else None


def _load_csv(path: Path, knowledge_date: date) -> RawPayload:
    raw = pl.read_csv(path, infer_schema_length=1000)
    normalised = _normalise_csv_columns(raw)
    typed = _transform_frame(normalised, knowledge_date)
    return RawPayload(
        source_id=_SOURCE_ID, dataset=_DATASET, fetch_date=knowledge_date, frame=typed
    )


def _normalise_csv_columns(df: pl.DataFrame) -> pl.DataFrame:
    rename = {c: c.strip().lower().replace(" ", "_") for c in df.columns}
    df = df.rename(rename)
    missing = _REQUIRED_CSV_COLS - set(df.columns)
    if missing:
        raise ValueError(
            f"Index membership CSV is missing required columns: {missing}. "
            f"Found columns: {df.columns}"
        )
    return df


def _transform_frame(df: pl.DataFrame, knowledge_date: date) -> pl.DataFrame:
    now = datetime.now(UTC)
    result = df.with_columns(
        [
            pl.col("effective_from").cast(pl.Date, strict=False),
            pl.lit("csv_import").alias("source"),
            pl.lit(knowledge_date).alias("knowledge_date"),
            pl.lit(now).alias("ingested_at"),
        ]
    )
    if "effective_to" in result.columns:
        result = result.with_columns(pl.col("effective_to").cast(pl.Date, strict=False))
    else:
        result = result.with_columns(pl.lit(None).cast(pl.Date).alias("effective_to"))

    keep = [
        "index_name", "symbol", "effective_from", "effective_to",
        "knowledge_date", "ingested_at",
    ]
    return result.select(keep)


def _load(conn: duckdb.DuckDBPyConnection, frame: pl.DataFrame) -> int:
    """Idempotent upsert: PK is (index_name, symbol, effective_from)."""
    if frame.height == 0:
        return 0
    conn.execute(
        """
        INSERT INTO fact_index_membership
        SELECT * FROM frame
        ON CONFLICT (index_name, symbol, effective_from) DO UPDATE SET
            effective_to = excluded.effective_to,
            knowledge_date = excluded.knowledge_date,
            ingested_at = excluded.ingested_at
        """
    )
    return frame.height


def _write_lake(cfg: AppConfig, payload: RawPayload) -> None:
    lake_dir = lake_path(
        payload.source_id, payload.dataset, payload.fetch_date.isoformat(), lake_root=cfg.paths.lake
    )
    lake_dir.mkdir(parents=True, exist_ok=True)
    dest = lake_dir / "part-0000.parquet"
    if not dest.exists():
        payload.frame.write_parquet(dest)
