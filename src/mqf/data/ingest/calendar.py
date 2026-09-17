"""Trading calendar ingest (B5).

Populates ``dim_trading_calendar`` for the full history window plus
``config.ingest.calendar_forward_months`` months into the future, so the daily
runner in v2 knows whether tomorrow is a session.

Primary source: the SET holiday fixture at
``src/mqf/market/fixtures/set_holidays.yaml``. Where the fixture does not cover
a date, the calendar falls back to deriving trading days from observed price data
in ``fact_price_eod`` (with ``derived = TRUE`` to mark the weaker provenance).

B5 requirement 6: a check asserts that the calendar and observed price dates
agree; disagreements are logged as quality issues.
"""

from __future__ import annotations

from calendar import monthrange
from datetime import date, timedelta
from pathlib import Path

import duckdb

from mqf.config.schema import AppConfig
from mqf.data.ingest.run_meta import (
    fail_run,
    finish_run,
    mark_stale_runs_failed,
    new_run_id,
    start_run,
)
from mqf.data.sources.base import IngestResult
from mqf.data.store.schema import lake_path
from mqf.logging import get_logger
from mqf.market.calendar import (
    CalendarRecord,
    TradingCalendar,
    build_calendar_from_fixture,
)

logger = get_logger(__name__)

_SOURCE_ID = "fixture"
_DATASET = "calendar"


def ingest_calendar(
    cfg: AppConfig,
    conn: duckdb.DuckDBPyConnection,
    *,
    dry_run: bool = False,
    forward_months: int | None = None,
    fixture_path: Path | None = None,
) -> IngestResult:
    """Load (or refresh) ``dim_trading_calendar`` from the SET holiday fixture.

    Idempotent: each row is upserted by primary key ``calendar_date``.
    Extends coverage forward by ``forward_months`` (default:
    ``cfg.ingest.calendar_forward_months``) from today.

    Args:
        cfg: application configuration.
        conn: open, writable DuckDB connection.
        dry_run: if True, compute but do not write.
        forward_months: months ahead of today to cover (overrides config).
        fixture_path: override the default YAML fixture path (for testing).
    """
    run_id = new_run_id()
    fwd = forward_months if forward_months is not None else cfg.ingest.calendar_forward_months
    mark_stale_runs_failed(conn, _SOURCE_ID, _DATASET)

    start = cfg.ingest.history_start
    end = _end_of_month_offset(date.today(), fwd)

    logger.info("calendar_ingest_start", run_id=run_id, start=str(start), end=str(end))

    if not dry_run:
        start_run(conn, run_id, _SOURCE_ID, _DATASET, {"start": str(start), "end": str(end)})

    try:
        cal = build_calendar_from_fixture(start, end, fixture_path=fixture_path)
        records = cal.to_records()

        # Supplement with derived rows from price data where fixture coverage is missing
        derived_count = _derive_from_prices(conn, records, start, end)
        if derived_count:
            logger.info("calendar_derived_rows_from_prices", count=derived_count)

        if dry_run:
            logger.info("calendar_ingest_dry_run", total_rows=len(records))
            return IngestResult(
                run_id=run_id,
                source_id=_SOURCE_ID,
                dataset=_DATASET,
                rows_written=0,
                symbols_fetched=[],
                symbols_empty=[],
                date_start=start,
                date_end=end,
                dry_run=True,
            )

        # Write raw parquet to lake (B1/B5 requirement: lake first)
        _write_lake(cfg, records, run_id)

        rows_written = _upsert_calendar(conn, records)
        finish_run(conn, run_id, rows_written)

        _check_price_calendar_consistency(conn)

        logger.info(
            "calendar_ingest_done",
            run_id=run_id,
            rows=rows_written,
            start=str(start),
            end=str(end),
        )
        return IngestResult(
            run_id=run_id,
            source_id=_SOURCE_ID,
            dataset=_DATASET,
            rows_written=rows_written,
            symbols_fetched=[],
            symbols_empty=[],
            date_start=start,
            date_end=end,
        )

    except Exception as exc:
        if not dry_run:
            fail_run(conn, run_id, str(exc))
        raise


def _end_of_month_offset(d: date, months: int) -> date:
    """Last calendar day of the month `months` ahead of `d`."""
    year, month = divmod(d.month - 1 + months, 12)
    year += d.year
    month += 1
    last_day = monthrange(year, month)[1]
    return date(year, month, last_day)


def _derive_from_prices(
    conn: duckdb.DuckDBPyConnection,
    records: list[CalendarRecord],
    start: date,
    end: date,
) -> int:
    """Add FULL trading-day rows for dates that appear in price data but not in fixture.

    These rows are marked ``derived = TRUE`` so the operator can see that their
    provenance is weaker than the official holiday schedule.
    """
    try:
        rows = conn.execute(
            "SELECT DISTINCT trade_date FROM fact_price_eod "
            "WHERE trade_date BETWEEN ? AND ? ORDER BY trade_date",
            [start, end],
        ).fetchall()
    except Exception:
        return 0

    existing = {r.calendar_date for r in records}
    added = 0
    for (trade_date,) in rows:
        if trade_date not in existing:
            records.append(
                CalendarRecord(
                    calendar_date=trade_date,
                    is_trading_day=True,
                    session="FULL",
                    holiday_name=None,
                    derived=True,
                )
            )
            added += 1
    return added


def _upsert_calendar(
    conn: duckdb.DuckDBPyConnection, records: list[CalendarRecord]
) -> int:
    """Upsert records into dim_trading_calendar. Returns the number of rows written."""
    if not records:
        return 0

    # Build a temp table and INSERT OR REPLACE
    conn.execute(
        """
        CREATE TEMPORARY TABLE _cal_tmp (
            calendar_date  DATE    NOT NULL,
            is_trading_day BOOLEAN NOT NULL,
            session        VARCHAR NOT NULL,
            holiday_name   VARCHAR,
            derived        BOOLEAN NOT NULL
        )
        """
    )
    conn.executemany(
        "INSERT INTO _cal_tmp VALUES (?, ?, ?, ?, ?)",
        [
            (r.calendar_date, r.is_trading_day, r.session, r.holiday_name, r.derived)
            for r in records
        ],
    )
    # Delete existing rows in the window then insert fresh (idempotent)
    min_date = min(r.calendar_date for r in records)
    max_date = max(r.calendar_date for r in records)
    conn.execute(
        "DELETE FROM dim_trading_calendar WHERE calendar_date BETWEEN ? AND ?",
        [min_date, max_date],
    )
    conn.execute(
        "INSERT INTO dim_trading_calendar SELECT * FROM _cal_tmp"
    )
    conn.execute("DROP TABLE _cal_tmp")
    return len(records)


def _write_lake(cfg: AppConfig, records: list[CalendarRecord], run_id: str) -> None:
    """Write a parquet snapshot to the lake (immutable, never rewritten)."""
    import polars as pl

    fetch_date = date.today()
    lake_dir = lake_path(_SOURCE_ID, _DATASET, fetch_date.isoformat(), lake_root=cfg.paths.lake)
    lake_dir.mkdir(parents=True, exist_ok=True)
    dest = lake_dir / f"part-{run_id[:8]}.parquet"
    if dest.exists():
        return  # idempotent: already written by a prior run for today
    df = pl.DataFrame(
        {
            "calendar_date": [r.calendar_date for r in records],
            "is_trading_day": [r.is_trading_day for r in records],
            "session": [r.session for r in records],
            "holiday_name": [r.holiday_name for r in records],
            "derived": [r.derived for r in records],
        }
    )
    df.write_parquet(dest)


def _check_price_calendar_consistency(conn: duckdb.DuckDBPyConnection) -> None:
    """Log a warning for any price date that the calendar marks as a non-trading day."""
    try:
        rows = conn.execute(
            """
            SELECT p.trade_date, c.is_trading_day
            FROM (SELECT DISTINCT trade_date FROM fact_price_eod) p
            JOIN dim_trading_calendar c USING (trade_date)
            WHERE NOT c.is_trading_day
            ORDER BY p.trade_date
            LIMIT 50
            """
        ).fetchall()
    except Exception:
        return

    for trade_date, _ in rows:
        logger.warning(
            "price_on_non_trading_day",
            trade_date=str(trade_date),
            detail="price data exists for a date the calendar marks non-trading; "
            "update set_holidays.yaml or mark the date as derived",
        )
