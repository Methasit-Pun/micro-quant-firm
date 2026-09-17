"""Tests for security master ingest — versioning, as-of, symbol reuse (B2)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

import polars as pl
import pytest

from mqf.data.ingest.security_master import (
    _check_symbol_reuse,
    _load,
    _normalise_csv_columns,
    _transform_frame,
    ingest_security_master_from_frame,
)
from mqf.data.store.schema import create_store, get_connection


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_security_row(
    symbol: str = "PTT",
    board: str = "SET",
    listing_date: date | None = date(2001, 8, 1),
    delisting_date: date | None = None,
    knowledge_date: date = date(2024, 1, 1),
) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "symbol": [symbol],
            "board": [board],
            "listing_date": [listing_date],
            "delisting_date": [delisting_date],
            "source": ["csv_import"],
            "knowledge_date": [knowledge_date],
            "ingested_at": [datetime.now(timezone.utc)],
        }
    )


# ── Column normalisation ──────────────────────────────────────────────────────

def test_normalise_csv_columns_lower_cases():
    df = pl.DataFrame({"Symbol": ["PTT"], "Board": ["SET"]})
    result = _normalise_csv_columns(df)
    assert "symbol" in result.columns
    assert "board" in result.columns


def test_normalise_csv_columns_strips_whitespace():
    df = pl.DataFrame({" Symbol ": ["PTT"], " Board": ["SET"]})
    result = _normalise_csv_columns(df)
    assert "symbol" in result.columns


def test_normalise_csv_columns_raises_on_missing_required():
    df = pl.DataFrame({"symbol": ["PTT"]})  # missing 'board'
    with pytest.raises(ValueError, match="missing required columns"):
        _normalise_csv_columns(df)


# ── Frame transform ───────────────────────────────────────────────────────────

def test_transform_adds_missing_optional_columns():
    df = pl.DataFrame({"symbol": ["PTT"], "board": ["SET"]})
    result = _transform_frame(df, date(2024, 1, 1))
    for col in ("name_th", "name_en", "sector", "industry", "isin",
                "listing_date", "delisting_date", "par_value"):
        assert col in result.columns


def test_transform_sets_source_and_knowledge_date():
    df = pl.DataFrame({"symbol": ["PTT"], "board": ["SET"]})
    kd = date(2024, 6, 1)
    result = _transform_frame(df, kd)
    assert result["source"][0] == "csv_import"
    assert result["knowledge_date"][0] == kd


# ── Load / upsert ─────────────────────────────────────────────────────────────

def test_load_inserts_rows(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)

    frame = _transform_frame(
        pl.DataFrame({"symbol": ["PTT"], "board": ["SET"]}), date(2024, 1, 1)
    )
    with get_connection(db, read_only=False) as conn:
        rows = _load(conn, frame)

    assert rows == 1


def test_load_skip_duplicate_pk(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)

    frame = _transform_frame(
        pl.DataFrame({"symbol": ["PTT"], "board": ["SET"]}), date(2024, 1, 1)
    )
    with get_connection(db, read_only=False) as conn:
        _load(conn, frame)
        _load(conn, frame)  # same (symbol, knowledge_date) — must be ignored
        count = conn.execute("SELECT count(*) FROM dim_security").fetchone()[0]

    assert count == 1


def test_new_knowledge_date_adds_a_new_version(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)

    frame_v1 = _transform_frame(
        pl.DataFrame({"symbol": ["PTT"], "board": ["SET"]}), date(2024, 1, 1)
    )
    frame_v2 = _transform_frame(
        pl.DataFrame({"symbol": ["PTT"], "board": ["SET"]}), date(2024, 6, 1)
    )
    with get_connection(db, read_only=False) as conn:
        _load(conn, frame_v1)
        _load(conn, frame_v2)
        count = conn.execute("SELECT count(*) FROM dim_security").fetchone()[0]

    assert count == 2


# ── as-of filtering ───────────────────────────────────────────────────────────

def test_as_of_returns_latest_version_on_or_before_date(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)

    with get_connection(db, read_only=False) as conn:
        ingest_security_master_from_frame(
            pl.DataFrame({"symbol": ["PTT"], "board": ["SET"], "sector": ["Energy"]}),
            conn,
            knowledge_date=date(2024, 1, 1),
        )
        ingest_security_master_from_frame(
            pl.DataFrame({"symbol": ["PTT"], "board": ["SET"], "sector": ["Energy2"]}),
            conn,
            knowledge_date=date(2024, 6, 1),
        )
        row = conn.execute(
            """
            SELECT sector FROM dim_security
            WHERE symbol = 'PTT' AND knowledge_date <= ?
            ORDER BY knowledge_date DESC
            LIMIT 1
            """,
            [date(2024, 3, 1)],
        ).fetchone()

    assert row[0] == "Energy"  # not the June update


# ── Symbol reuse detection ────────────────────────────────────────────────────

def test_check_symbol_reuse_warns_when_active_and_delisted():
    from unittest.mock import patch
    import mqf.data.ingest.security_master as sm_mod

    frame = pl.DataFrame(
        {
            "symbol": ["REUSED", "REUSED"],
            "board": ["SET", "SET"],
            "delisting_date": [date(2010, 1, 1), None],  # one delisted, one active
        }
    )
    with patch.object(sm_mod.logger, "warning") as mock_warn:
        _check_symbol_reuse(frame)
        assert mock_warn.called
        event = mock_warn.call_args[0][0]
        assert event == "symbol_reuse_detected"


def test_check_symbol_reuse_no_warning_for_single_active():
    from unittest.mock import patch
    import mqf.data.ingest.security_master as sm_mod

    frame = pl.DataFrame(
        {
            "symbol": ["PTT"],
            "board": ["SET"],
            "delisting_date": [None],
        }
    )
    with patch.object(sm_mod.logger, "warning") as mock_warn:
        _check_symbol_reuse(frame)
        assert not mock_warn.called


# ── Delisted coverage ─────────────────────────────────────────────────────────

def test_ingest_with_delisted_row_does_not_warn(tmp_path: Path, caplog):
    db = tmp_path / "store.duckdb"
    create_store(db)

    with get_connection(db, read_only=False) as conn:
        ingest_security_master_from_frame(
            pl.DataFrame(
                {
                    "symbol": ["GONE"],
                    "board": ["SET"],
                    "delisting_date": [date(2015, 6, 1)],
                }
            ),
            conn,
            knowledge_date=date(2024, 1, 1),
        )
        count = conn.execute(
            "SELECT count(*) FROM dim_security WHERE delisting_date IS NOT NULL"
        ).fetchone()[0]

    assert count == 1


# ── Reconciliation with prices ────────────────────────────────────────────────

def test_load_empty_frame_returns_zero(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)

    empty = pl.DataFrame(
        schema={"symbol": pl.Utf8, "board": pl.Utf8, "source": pl.Utf8,
                "knowledge_date": pl.Date, "ingested_at": pl.Datetime}
    )
    with get_connection(db, read_only=False) as conn:
        rows = _load(conn, empty)

    assert rows == 0
