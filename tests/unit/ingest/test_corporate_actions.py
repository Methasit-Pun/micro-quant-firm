"""Tests for corporate action ingest (B3)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from unittest.mock import patch

import polars as pl
import pytest

from mqf.data.ingest.corporate_actions import (
    _load,
    _merge_supplemental_csv,
    _resolve_symbols,
    _transform,
    ingest_corporate_actions,
    ingest_corporate_actions_from_frame,
)
from mqf.data.sources.base import RawPayload
from mqf.data.store.schema import create_store, get_connection


def _corp_action_frame(symbol: str = "PTT", ex_date: date = date(2024, 1, 15)) -> pl.DataFrame:
    return pl.DataFrame(
        {"symbol": [symbol], "action_type": ["CASH_DIV"], "ex_date": [ex_date], "value": [1.0]}
    )


# ── _transform ────────────────────────────────────────────────────────────────

def test_transform_empty_frame_returns_schema_frame():
    result = _transform(pl.DataFrame(schema={"symbol": pl.Utf8}), "yfinance")
    assert result.height == 0
    assert "knowledge_date" in result.columns


def test_transform_uses_announce_date_as_knowledge_date_when_present():
    frame = pl.DataFrame(
        {
            "symbol": ["PTT"],
            "action_type": ["CASH_DIV"],
            "ex_date": [date(2024, 3, 1)],
            "announce_date": [date(2024, 2, 15)],
        }
    )
    result = _transform(frame, "yfinance")
    assert result["knowledge_date"][0] == date(2024, 2, 15)
    assert result["knowledge_date_estimated"][0] is False


def test_transform_falls_back_to_ex_date_when_announce_date_missing():
    frame = pl.DataFrame(
        {"symbol": ["PTT"], "action_type": ["SPLIT"], "ex_date": [date(2024, 3, 1)]}
    )
    result = _transform(frame, "yfinance")
    assert result["knowledge_date"][0] == date(2024, 3, 1)
    assert result["knowledge_date_estimated"][0] is True


def test_transform_defaults_currency_to_thb():
    frame = pl.DataFrame(
        {"symbol": ["PTT"], "action_type": ["SPLIT"], "ex_date": [date(2024, 3, 1)]}
    )
    result = _transform(frame, "yfinance")
    assert result["currency"][0] == "THB"


# ── _load ─────────────────────────────────────────────────────────────────────

def test_load_empty_frame_returns_zero(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    with get_connection(db, read_only=False) as conn:
        empty = pl.DataFrame(schema={"symbol": pl.Utf8})
        rows = _load(conn, empty, date(2024, 1, 1), date(2024, 1, 31))
    assert rows == 0


def test_load_is_idempotent(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    frame = _transform(_corp_action_frame(), "yfinance")
    with get_connection(db, read_only=False) as conn:
        _load(conn, frame, date(2024, 1, 1), date(2024, 12, 31))
        _load(conn, frame, date(2024, 1, 1), date(2024, 12, 31))
        count = conn.execute("SELECT count(*) FROM fact_corporate_action").fetchone()[0]
    assert count == 1


# ── ingest_corporate_actions_from_frame ────────────────────────────────────────

def test_ingest_from_frame_stores_rows(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    with get_connection(db, read_only=False) as conn:
        rows = ingest_corporate_actions_from_frame(_corp_action_frame(), conn)
    assert rows == 1


def test_ingest_from_frame_empty_returns_zero(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    with get_connection(db, read_only=False) as conn:
        rows = ingest_corporate_actions_from_frame(pl.DataFrame(schema={"symbol": pl.Utf8}), conn)
    assert rows == 0


# ── _resolve_symbols ────────────────────────────────────────────────────────

def test_resolve_symbols_uses_explicit_list_when_given(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    with get_connection(db, read_only=False) as conn:
        assert _resolve_symbols(conn, ["PTT", "AOT"]) == ["PTT", "AOT"]


def test_resolve_symbols_falls_back_to_security_master(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    with get_connection(db, read_only=False) as conn:
        conn.execute(
            "INSERT INTO dim_security (symbol, board, source, knowledge_date, ingested_at) "
            "VALUES ('PTT', 'SET', 'csv_import', ?, now())",
            [date(2024, 1, 1)],
        )
        assert _resolve_symbols(conn, None) == ["PTT"]


def test_resolve_symbols_returns_empty_on_query_error(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    with get_connection(db, read_only=False) as conn:
        conn.execute("DROP TABLE dim_security")
        assert _resolve_symbols(conn, None) == []


# ── _merge_supplemental_csv ─────────────────────────────────────────────────

def test_merge_supplemental_csv_missing_columns_warns_and_returns_original(tmp_path: Path):
    csv_path = tmp_path / "supp.csv"
    csv_path.write_text("symbol,action_type\nPTT,STOCK_DIV\n")  # missing ex_date
    original = _corp_action_frame(symbol="AOT", ex_date=date(2024, 1, 1))

    import mqf.data.ingest.corporate_actions as ca_mod

    with patch.object(ca_mod.logger, "warning") as mock_warn:
        result = _merge_supplemental_csv(original, csv_path, date(2024, 1, 1), date(2024, 12, 31))
        assert mock_warn.called

    assert result.height == 1
    assert result["symbol"][0] == "AOT"


def test_merge_supplemental_csv_adds_rows_within_window(tmp_path: Path):
    csv_path = tmp_path / "supp.csv"
    csv_path.write_text("symbol,action_type,ex_date\nPTT,STOCK_DIV,2024-06-01\n")
    original = pl.DataFrame(schema={"symbol": pl.Utf8, "action_type": pl.Utf8, "ex_date": pl.Date})

    result = _merge_supplemental_csv(original, csv_path, date(2024, 1, 1), date(2024, 12, 31))

    assert result.height == 1
    assert result["symbol"][0] == "PTT"


def test_merge_supplemental_csv_filters_outside_window(tmp_path: Path):
    csv_path = tmp_path / "supp.csv"
    csv_path.write_text("symbol,action_type,ex_date\nPTT,STOCK_DIV,2030-06-01\n")
    original = pl.DataFrame(schema={"symbol": pl.Utf8, "action_type": pl.Utf8, "ex_date": pl.Date})

    result = _merge_supplemental_csv(original, csv_path, date(2024, 1, 1), date(2024, 12, 31))

    assert result.height == 0


def test_merge_supplemental_csv_warns_on_unknown_action_type(tmp_path: Path):
    csv_path = tmp_path / "supp.csv"
    csv_path.write_text("symbol,action_type,ex_date\nPTT,BONUS_ISSUE,2024-06-01\n")
    original = pl.DataFrame(schema={"symbol": pl.Utf8, "action_type": pl.Utf8, "ex_date": pl.Date})

    import mqf.data.ingest.corporate_actions as ca_mod

    with patch.object(ca_mod.logger, "warning") as mock_warn:
        _merge_supplemental_csv(original, csv_path, date(2024, 1, 1), date(2024, 12, 31))
        events = [c.args[0] for c in mock_warn.call_args_list]

    assert "supplemental_csv_unknown_action_type" in events


def test_merge_supplemental_csv_returns_original_on_read_failure(tmp_path: Path):
    missing_path = tmp_path / "does_not_exist.csv"
    original = _corp_action_frame(symbol="AOT", ex_date=date(2024, 1, 1))

    result = _merge_supplemental_csv(original, missing_path, date(2024, 1, 1), date(2024, 12, 31))

    assert result.equals(original)


# ── ingest_corporate_actions (end-to-end) ──────────────────────────────────────

def _cfg(tmp_path: Path, **overrides):
    from mqf.config import load_config

    base = {"paths": {"store": str(tmp_path / "store.duckdb"), "lake": str(tmp_path / "lake")}}
    base.update(overrides)
    return load_config(overrides=base)


def test_ingest_raises_when_source_disabled(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path, ingest={"corporate_actions_primary": "csv_import_disabled"})
    with get_connection(db, read_only=False) as conn:
        with pytest.raises(ValueError, match="not enabled"):
            ingest_corporate_actions(cfg, conn)


def test_ingest_no_symbols_returns_early(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)
    with get_connection(db, read_only=False) as conn:
        result = ingest_corporate_actions(cfg, conn, symbols=[])
    assert result.rows_written == 0
    assert result.symbols_fetched == []


def test_ingest_dry_run_writes_nothing(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)
    fake_payload = RawPayload(
        source_id="yfinance",
        dataset="corporate_actions",
        fetch_date=date(2024, 1, 1),
        frame=_corp_action_frame(),
    )
    with patch(
        "mqf.data.ingest.corporate_actions.YFinanceCorporateActionAdapter.fetch",
        return_value=fake_payload,
    ):
        with get_connection(db, read_only=False) as conn:
            result = ingest_corporate_actions(cfg, conn, symbols=["PTT"], dry_run=True)
            count = conn.execute("SELECT count(*) FROM fact_corporate_action").fetchone()[0]

    assert result.dry_run is True
    assert result.rows_written == 0
    assert count == 0


def test_ingest_full_flow_writes_rows(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)
    fake_payload = RawPayload(
        source_id="yfinance",
        dataset="corporate_actions",
        fetch_date=date(2024, 1, 1),
        frame=_corp_action_frame(),
    )
    with patch(
        "mqf.data.ingest.corporate_actions.YFinanceCorporateActionAdapter.fetch",
        return_value=fake_payload,
    ):
        with get_connection(db, read_only=False) as conn:
            result = ingest_corporate_actions(cfg, conn, symbols=["PTT"], full=True)

    assert result.rows_written == 1
    assert result.symbols_fetched == ["PTT"]


def test_ingest_failure_marks_run_failed(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)
    with patch(
        "mqf.data.ingest.corporate_actions.YFinanceCorporateActionAdapter.fetch",
        side_effect=RuntimeError("boom"),
    ):
        with get_connection(db, read_only=False) as conn:
            with pytest.raises(RuntimeError, match="boom"):
                ingest_corporate_actions(cfg, conn, symbols=["PTT"], full=True)
            status = conn.execute(
                "SELECT status FROM meta_ingest_run ORDER BY started_at DESC LIMIT 1"
            ).fetchone()[0]
    assert status == "failed"
