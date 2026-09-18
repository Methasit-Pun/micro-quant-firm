"""Tests for trading calendar ingest (B5)."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest

from mqf.data.ingest.calendar import (
    _check_price_calendar_consistency,
    _derive_from_prices,
    _end_of_month_offset,
    _upsert_calendar,
    ingest_calendar,
)
from mqf.data.store.schema import create_store, get_connection
from mqf.market.calendar import CalendarRecord

# ── _end_of_month_offset ────────────────────────────────────────────────────

def test_end_of_month_offset_same_year():
    assert _end_of_month_offset(date(2024, 1, 15), 1) == date(2024, 2, 29)  # leap year


def test_end_of_month_offset_zero_months_is_current_month_end():
    assert _end_of_month_offset(date(2024, 3, 10), 0) == date(2024, 3, 31)


def test_end_of_month_offset_rolls_over_year():
    assert _end_of_month_offset(date(2024, 11, 1), 3) == date(2025, 2, 28)


# ── _upsert_calendar ─────────────────────────────────────────────────────────

def test_upsert_calendar_empty_records_returns_zero(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    with get_connection(db, read_only=False) as conn:
        assert _upsert_calendar(conn, []) == 0


def test_upsert_calendar_writes_and_is_idempotent(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    records = [
        CalendarRecord(date(2024, 1, 2), True, "FULL", None, False),
        CalendarRecord(date(2024, 1, 1), False, "CLOSED", "New Year", False),
    ]
    with get_connection(db, read_only=False) as conn:
        _upsert_calendar(conn, records)
        _upsert_calendar(conn, records)  # re-run must not duplicate
        count = conn.execute("SELECT count(*) FROM dim_trading_calendar").fetchone()[0]
    assert count == 2


# ── _derive_from_prices ───────────────────────────────────────────────────────

def test_derive_from_prices_adds_dates_missing_from_fixture(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    extra_date = date(2024, 5, 20)
    with get_connection(db, read_only=False) as conn:
        conn.execute(
            "INSERT INTO fact_price_eod (symbol, trade_date, source, knowledge_date, ingested_at) "
            "VALUES ('PTT', ?, 'yfinance', ?, now())",
            [extra_date, extra_date],
        )
        records: list[CalendarRecord] = []
        added = _derive_from_prices(conn, records, date(2024, 5, 1), date(2024, 5, 31))

    assert added == 1
    assert records[0].calendar_date == extra_date
    assert records[0].derived is True


def test_derive_from_prices_skips_dates_already_present(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    existing_date = date(2024, 5, 20)
    with get_connection(db, read_only=False) as conn:
        conn.execute(
            "INSERT INTO fact_price_eod (symbol, trade_date, source, knowledge_date, ingested_at) "
            "VALUES ('PTT', ?, 'yfinance', ?, now())",
            [existing_date, existing_date],
        )
        records = [CalendarRecord(existing_date, True, "FULL", None, False)]
        added = _derive_from_prices(conn, records, date(2024, 5, 1), date(2024, 5, 31))

    assert added == 0
    assert len(records) == 1


# ── _check_price_calendar_consistency ─────────────────────────────────────────

def test_check_price_calendar_consistency_warns_on_mismatch(tmp_path: Path):
    from unittest.mock import patch

    import mqf.data.ingest.calendar as cal_mod

    db = tmp_path / "store.duckdb"
    create_store(db)
    non_trading = date(2024, 1, 1)  # New Year's Day
    with get_connection(db, read_only=False) as conn:
        conn.execute(
            "INSERT INTO dim_trading_calendar VALUES (?, FALSE, 'CLOSED', 'New Year', FALSE)",
            [non_trading],
        )
        conn.execute(
            "INSERT INTO fact_price_eod (symbol, trade_date, source, knowledge_date, ingested_at) "
            "VALUES ('PTT', ?, 'yfinance', ?, now())",
            [non_trading, non_trading],
        )
        with patch.object(cal_mod.logger, "warning") as mock_warn:
            _check_price_calendar_consistency(conn)
            assert mock_warn.called
            assert mock_warn.call_args[0][0] == "price_on_non_trading_day"


def test_check_price_calendar_consistency_silent_when_consistent(tmp_path: Path):
    from unittest.mock import patch

    import mqf.data.ingest.calendar as cal_mod

    db = tmp_path / "store.duckdb"
    create_store(db)
    trading_day = date(2024, 1, 2)
    with get_connection(db, read_only=False) as conn:
        conn.execute(
            "INSERT INTO dim_trading_calendar VALUES (?, TRUE, 'FULL', NULL, FALSE)",
            [trading_day],
        )
        conn.execute(
            "INSERT INTO fact_price_eod (symbol, trade_date, source, knowledge_date, ingested_at) "
            "VALUES ('PTT', ?, 'yfinance', ?, now())",
            [trading_day, trading_day],
        )
        with patch.object(cal_mod.logger, "warning") as mock_warn:
            _check_price_calendar_consistency(conn)
            assert not mock_warn.called


# ── ingest_calendar (end-to-end) ──────────────────────────────────────────────

def _narrow_cfg(tmp_path: Path, **overrides):
    from mqf.config import load_config

    base = {
        "paths": {"store": str(tmp_path / "store.duckdb"), "lake": str(tmp_path / "lake")},
        "ingest": {"history_start": date.today() - timedelta(days=5)},
    }
    base.update(overrides)
    return load_config(overrides=base)


def test_ingest_calendar_dry_run_writes_nothing(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _narrow_cfg(tmp_path)

    with get_connection(db, read_only=False) as conn:
        result = ingest_calendar(cfg, conn, dry_run=True, forward_months=0)
        count = conn.execute("SELECT count(*) FROM dim_trading_calendar").fetchone()[0]

    assert result.dry_run is True
    assert result.rows_written == 0
    assert count == 0


def test_ingest_calendar_writes_rows_and_is_idempotent(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _narrow_cfg(tmp_path)

    with get_connection(db, read_only=False) as conn:
        result = ingest_calendar(cfg, conn, forward_months=0)
        first_count = conn.execute("SELECT count(*) FROM dim_trading_calendar").fetchone()[0]
        ingest_calendar(cfg, conn, forward_months=0)  # re-run
        second_count = conn.execute("SELECT count(*) FROM dim_trading_calendar").fetchone()[0]

    assert result.rows_written > 0
    assert first_count == second_count


def test_ingest_calendar_failure_marks_run_failed(tmp_path: Path):
    from unittest.mock import patch

    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _narrow_cfg(tmp_path)

    with get_connection(db, read_only=False) as conn:
        with patch(
            "mqf.data.ingest.calendar.build_calendar_from_fixture",
            side_effect=RuntimeError("boom"),
        ), pytest.raises(RuntimeError, match="boom"):
            ingest_calendar(cfg, conn, forward_months=0)

        status = conn.execute(
            "SELECT status FROM meta_ingest_run ORDER BY started_at DESC LIMIT 1"
        ).fetchone()[0]
    assert status == "failed"
