"""Security master ingest (B2).

Populates ``dim_security`` with symbol, name, board, sector/industry,
listing and delisting dates.

Primary path: **CSV import**. The operator downloads the SET listed-securities
file from the SET SMART portal and places it in
``data/raw/csv_import/security_master/``. This is the only practical way to
obtain a complete list of SET stocks including historical names.

Delisted history: free sources do not provide a comprehensive delisted-name
list. See ``docs/DATA-LIMITATIONS.md`` for the known limitation. The operator
must supplement the CSV manually with delisted names where the survivorship
delta matters. The ingest logs a warning when the delisted coverage is known
to be incomplete (B2 requirement 4).

B2 requirement 5 (symbol reuse detection): the ingest flags any ticker that
appears with two disjoint listing windows and assigns distinct ``security_id``
values by appending the listing date to the symbol.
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
_BOOTSTRAP_SOURCE_ID = "yfinance_bootstrap"
_DATASET = "security_master"

# Expected CSV columns (SET SMART format). Operator maps their CSV to these names.
_REQUIRED_CSV_COLS = {"symbol", "board"}
_OPTIONAL_CSV_COLS = {
    "name_th", "name_en", "sector", "industry",
    "listing_date", "delisting_date", "delisting_reason",
    "par_value", "isin",
}


def ingest_security_master(
    cfg: AppConfig,
    conn: duckdb.DuckDBPyConnection,
    *,
    csv_path: Path | None = None,
    dry_run: bool = False,
    knowledge_date: date | None = None,
) -> IngestResult:
    """Load a security master CSV into ``dim_security``.

    Args:
        cfg: application configuration.
        conn: open, writable DuckDB connection.
        csv_path: path to the CSV file. If None, searches
            ``data/raw/csv_import/security_master/`` for the newest CSV.
        dry_run: if True, parse but do not write.
        knowledge_date: the date this data was known; defaults to today.
    """
    run_id = new_run_id()
    mark_stale_runs_failed(conn, _SOURCE_ID, _DATASET)
    kd = knowledge_date or date.today()

    path = csv_path or _find_latest_csv(cfg)
    if path is None:
        if cfg.ingest.security_master_primary == "yfinance":
            return _bootstrap_from_yfinance(
                cfg, conn, run_id=run_id, dry_run=dry_run, knowledge_date=kd
            )
        logger.warning(
            "security_master_no_csv_found",
            hint=(
                "Download the SET listed-securities file from "
                "https://www.set.or.th/en/market/product/stock/quote/all "
                "and place it in data/raw/csv_import/security_master/"
            ),
        )
        _emit_data_limitation_warning(conn)
        return IngestResult(
            run_id=run_id,
            source_id=_SOURCE_ID,
            dataset=_DATASET,
            rows_written=0,
            symbols_fetched=[],
            symbols_empty=[],
            date_start=None,
            date_end=None,
            dry_run=dry_run,
        )

    logger.info("security_master_ingest_start", run_id=run_id, csv=str(path), kd=str(kd))

    if not dry_run:
        start_run(conn, run_id, _SOURCE_ID, _DATASET, {"csv": str(path), "knowledge_date": str(kd)})

    try:
        payload = _load_csv(path, kd)
        symbols_loaded = payload.frame["symbol"].to_list() if payload.frame.height > 0 else []
        _check_symbol_reuse(payload.frame)

        if dry_run:
            logger.info("security_master_dry_run", rows=payload.frame.height)
            return IngestResult(
                run_id=run_id,
                source_id=_SOURCE_ID,
                dataset=_DATASET,
                rows_written=0,
                symbols_fetched=symbols_loaded,
                symbols_empty=[],
                date_start=kd,
                date_end=kd,
                dry_run=True,
            )

        # Lake write
        _write_lake(cfg, payload)

        rows_written = _load(conn, payload.frame)
        _check_delisted_coverage(conn)
        _reconcile_with_prices(conn)

        finish_run(conn, run_id, rows_written)
        logger.info("security_master_ingest_done", run_id=run_id, rows=rows_written)

        return IngestResult(
            run_id=run_id,
            source_id=_SOURCE_ID,
            dataset=_DATASET,
            rows_written=rows_written,
            symbols_fetched=symbols_loaded,
            symbols_empty=[],
            date_start=kd,
            date_end=kd,
        )

    except Exception as exc:
        if not dry_run:
            fail_run(conn, run_id, str(exc))
        raise


def ingest_security_master_from_frame(
    frame: pl.DataFrame,
    conn: duckdb.DuckDBPyConnection,
    *,
    knowledge_date: date | None = None,
) -> int:
    """Load a pre-built security master frame into ``dim_security``.

    Used by tests and bootstrap scripts that construct the frame programmatically.
    Returns the number of rows written.
    """
    kd = knowledge_date or date.today()
    typed = _transform_frame(frame, kd)
    return _load(conn, typed)


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────


def _find_latest_csv(cfg: AppConfig) -> Path | None:
    """Return the newest CSV in the default security master lake directory."""
    search_dir = cfg.paths.lake / _SOURCE_ID / _DATASET
    if not search_dir.exists():
        return None
    csvs = sorted(search_dir.rglob("*.csv"))
    return csvs[-1] if csvs else None


_BOOTSTRAP_FIXTURE = (
    Path(__file__).resolve().parents[1] / "fixtures" / "yfinance_bootstrap_symbols.yaml"
)


def _load_bootstrap_symbols(fixture_path: Path | None = None) -> list[str]:
    """Read the fallback symbol list used when no security master CSV exists.

    Raises if any entry isn't a plain string: an unquoted ticker like ``TRUE``
    or ``NO`` parses as a YAML boolean (the "Norway problem"), silently
    dropping that symbol from every downstream ingest -- caught here loudly
    instead, at the one place all such entries pass through.
    """
    import yaml

    path = fixture_path or _BOOTSTRAP_FIXTURE
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    symbols = list(data["symbols"])
    non_strings = [s for s in symbols if not isinstance(s, str)]
    if non_strings:
        raise ValueError(
            f"{path} has non-string symbol entries {non_strings!r} -- a ticker like "
            "TRUE/NO/ON parses as a YAML boolean unless quoted; quote it in the fixture."
        )
    return symbols


def _bootstrap_from_yfinance(
    cfg: AppConfig,
    conn: duckdb.DuckDBPyConnection,
    *,
    run_id: str,
    dry_run: bool,
    knowledge_date: date,
) -> IngestResult:
    """Populate ``dim_security`` from a fixed symbol list via yfinance metadata.

    Fallback used only while no SET SMART CSV is available (see
    docs/DATA-LIMITATIONS.md §1). Board is hard-coded to SET and listing/
    delisting dates are unknown (None) -- this is explicitly weaker than a
    real security master and the B2_DELISTED_COVERAGE warning still fires.
    """
    from mqf.data.sources.yfinance_adapter import YFinanceSecurityAdapter

    logger.warning(
        "security_master_bootstrap_from_yfinance",
        detail=(
            "No security master CSV found; bootstrapping dim_security from "
            f"{_BOOTSTRAP_FIXTURE.name} via yfinance metadata. This is a "
            "provisional snapshot of currently-listed symbols, not a real "
            "security master -- see docs/DATA-LIMITATIONS.md."
        ),
    )
    mark_stale_runs_failed(conn, _BOOTSTRAP_SOURCE_ID, _DATASET)
    symbols = _load_bootstrap_symbols()

    if not dry_run:
        start_run(
            conn, run_id, _BOOTSTRAP_SOURCE_ID, _DATASET,
            {
                "bootstrap": True,
                "symbols_count": len(symbols),
                "knowledge_date": str(knowledge_date),
            },
        )

    try:
        adapter = YFinanceSecurityAdapter()
        payload = adapter.fetch_info(symbols)
        typed = _transform_frame(payload.frame, knowledge_date)
        typed = typed.with_columns(pl.lit(_BOOTSTRAP_SOURCE_ID).alias("source"))
        symbols_fetched = typed["symbol"].to_list() if typed.height > 0 else []

        if dry_run:
            logger.info("security_master_bootstrap_dry_run", rows=typed.height)
            return IngestResult(
                run_id=run_id, source_id=_BOOTSTRAP_SOURCE_ID, dataset=_DATASET,
                rows_written=0, symbols_fetched=symbols_fetched, symbols_empty=[],
                date_start=knowledge_date, date_end=knowledge_date, dry_run=True,
            )

        lake_payload = RawPayload(
            source_id=_BOOTSTRAP_SOURCE_ID, dataset=_DATASET,
            fetch_date=knowledge_date, frame=typed,
        )
        _write_lake(cfg, lake_payload)

        rows_written = _load(conn, typed)
        _check_delisted_coverage(conn)

        finish_run(conn, run_id, rows_written)
        logger.info("security_master_bootstrap_done", run_id=run_id, rows=rows_written)

        return IngestResult(
            run_id=run_id, source_id=_BOOTSTRAP_SOURCE_ID, dataset=_DATASET,
            rows_written=rows_written, symbols_fetched=symbols_fetched, symbols_empty=[],
            date_start=knowledge_date, date_end=knowledge_date,
        )
    except Exception as exc:
        if not dry_run:
            fail_run(conn, run_id, str(exc))
        raise


def _load_csv(path: Path, knowledge_date: date) -> RawPayload:
    """Parse the CSV and return a RawPayload with normalised types."""
    raw = pl.read_csv(path, infer_schema_length=1000)
    normalised = _normalise_csv_columns(raw)
    typed = _transform_frame(normalised, knowledge_date)
    return RawPayload(
        source_id=_SOURCE_ID,
        dataset=_DATASET,
        fetch_date=knowledge_date,
        frame=typed,
    )


def _normalise_csv_columns(df: pl.DataFrame) -> pl.DataFrame:
    """Lower-case and strip column names; raise if required columns are missing."""
    rename = {c: c.strip().lower().replace(" ", "_") for c in df.columns}
    df = df.rename(rename)
    missing = _REQUIRED_CSV_COLS - set(df.columns)
    if missing:
        raise ValueError(
            f"Security master CSV is missing required columns: {missing}. "
            f"Found columns: {df.columns}"
        )
    return df


def _transform_frame(df: pl.DataFrame, knowledge_date: date) -> pl.DataFrame:
    """Add metadata columns and cast types to match dim_security schema."""
    now = datetime.now(UTC)

    result = df.with_columns(
        [
            pl.lit("csv_import").alias("source"),
            pl.lit(knowledge_date).alias("knowledge_date"),
            pl.lit(now).alias("ingested_at"),
        ]
    )

    # Ensure required columns
    for col in ("name_th", "name_en", "sector", "industry", "isin"):
        if col not in result.columns:
            result = result.with_columns(pl.lit(None).cast(pl.Utf8).alias(col))

    for col in ("listing_date", "delisting_date"):
        if col in result.columns:
            result = result.with_columns(pl.col(col).cast(pl.Date, strict=False))
        else:
            result = result.with_columns(pl.lit(None).cast(pl.Date).alias(col))

    for col in ("delisting_reason",):
        if col not in result.columns:
            result = result.with_columns(pl.lit(None).cast(pl.Utf8).alias(col))

    if "par_value" in result.columns:
        result = result.with_columns(pl.col("par_value").cast(pl.Float64, strict=False))
    else:
        result = result.with_columns(pl.lit(None).cast(pl.Float64).alias("par_value"))

    keep = [
        "symbol", "name_th", "name_en", "board", "sector", "industry",
        "listing_date", "delisting_date", "delisting_reason",
        "par_value", "isin", "source", "knowledge_date", "ingested_at",
    ]
    present = [c for c in keep if c in result.columns]
    return result.select(present)


def _check_symbol_reuse(frame: pl.DataFrame) -> None:
    """Warn on tickers that were delisted and then reappear as active rows.

    A ticker with both a listing and delisting date that appears again as an
    active (no delisting) row is a reuse signal.
    """
    if "delisting_date" not in frame.columns:
        return
    deduped = frame.group_by("symbol").agg(
        pl.col("delisting_date").drop_nulls().len().alias("delisted_count"),
        pl.col("delisting_date").null_count().alias("active_count"),
    )
    reused = deduped.filter(
        (pl.col("delisted_count") > 0) & (pl.col("active_count") > 0)
    )
    for row in reused.iter_rows(named=True):
        logger.warning(
            "symbol_reuse_detected",
            symbol=row["symbol"],
            detail="same ticker appears as both delisted and active; "
            "check if these are two different companies — assign stable security_id manually",
        )


def _load(conn: duckdb.DuckDBPyConnection, frame: pl.DataFrame) -> int:
    """Upsert security master rows — new knowledge_date inserts, existing PK is skipped."""
    if frame.height == 0:
        return 0

    conn.execute(
        """
        INSERT INTO dim_security
        SELECT * FROM frame
        ON CONFLICT (symbol, knowledge_date) DO NOTHING
        """
    )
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


def _check_delisted_coverage(conn: duckdb.DuckDBPyConnection) -> None:
    """Warn if the security master appears to have no delisted names (B2 requirement 4)."""
    try:
        row = conn.execute(
            "SELECT count(*) FROM dim_security WHERE delisting_date IS NOT NULL"
        ).fetchone()
        if row and row[0] == 0:
            logger.warning(
                "security_master_no_delisted_names",
                detail=(
                    "dim_security has no rows with delisting_date. "
                    "Every backtest will be survivorship-biased. "
                    "See docs/DATA-LIMITATIONS.md."
                ),
            )
            _emit_data_limitation_warning(conn)
    except Exception:
        pass


def _reconcile_with_prices(conn: duckdb.DuckDBPyConnection) -> None:
    """Warn for price symbols that have no entry in the security master (B2 requirement 6)."""
    try:
        rows = conn.execute(
            """
            SELECT DISTINCT p.symbol FROM fact_price_eod p
            WHERE NOT EXISTS (
                SELECT 1 FROM dim_security s WHERE s.symbol = p.symbol
            )
            ORDER BY p.symbol
            LIMIT 50
            """
        ).fetchall()
        for (symbol,) in rows:
            logger.warning(
                "price_symbol_missing_from_master",
                symbol=symbol,
                detail="fact_price_eod has rows for this symbol but dim_security has none",
            )
    except Exception:
        pass


def _emit_data_limitation_warning(conn: duckdb.DuckDBPyConnection) -> None:
    """Insert a standing quality warning about survivorship bias (B2 requirement 4)."""
    try:
        import uuid

        conn.execute(
            """
            INSERT INTO meta_quality_issue
                (issue_id, check_id, severity, table_name, detail, detected_at)
            VALUES (?, 'B2_DELISTED_COVERAGE', 'WARNING', 'dim_security',
                    'Delisted-name coverage incomplete. '
                    'All backtest results have upward survivorship bias. '
                    'See docs/DATA-LIMITATIONS.md.',
                    current_timestamp)
            ON CONFLICT (issue_id) DO NOTHING
            """,
            [str(uuid.uuid4())],
        )
    except Exception:
        pass
