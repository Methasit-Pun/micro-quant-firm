"""Golden tests for corporate action ingest — fixture with each action type (B3).

These tests use hand-computed expected values to verify that the ingest
transform produces correct ``knowledge_date`` and ``knowledge_date_estimated``
values, and that the idempotent load works for each action type.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl
import pytest

from mqf.data.ingest.corporate_actions import (
    _load,
    _transform,
    ingest_corporate_actions_from_frame,
)
from mqf.data.store.schema import create_store, get_connection

# ── Fixtures ──────────────────────────────────────────────────────────────────

_ACTIONS = [
    # (symbol, action_type, ex_date, announce_date, value, ratio_from, ratio_to)
    ("PTT",  "CASH_DIV",      date(2024, 4, 25), date(2024, 3, 15), 1.50, None, None),
    ("AOT",  "SPLIT",         date(2024, 5, 10), None,              None, 1.0,  5.0),
    ("TMB",  "REVERSE_SPLIT", date(2023, 8, 1),  None,              None, 10.0, 1.0),
    ("KTB",  "STOCK_DIV",     date(2024, 6, 1),  date(2024, 4, 20), None, None, None),
    ("MINT", "RIGHTS",        date(2024, 7, 15), date(2024, 6, 1),  1.25, None, None),
    ("HANA", "PAR_CHANGE",    date(2023, 1, 5),  date(2022, 12, 1), None, None, None),
]


def _make_raw_frame(rows: list[tuple] | None = None) -> pl.DataFrame:
    data = rows or _ACTIONS
    return pl.DataFrame(
        {
            "symbol":        [r[0] for r in data],
            "action_type":   [r[1] for r in data],
            "ex_date":       [r[2] for r in data],
            "announce_date": [r[3] for r in data],
            "value":         [r[4] for r in data],
            "ratio_from":    [r[5] for r in data],
            "ratio_to":      [r[6] for r in data],
            "currency":      ["THB"] * len(data),
        }
    )


# ── knowledge_date rules ──────────────────────────────────────────────────────

def test_knowledge_date_equals_announce_date_when_known():
    raw = _make_raw_frame([
        ("PTT", "CASH_DIV", date(2024, 4, 25), date(2024, 3, 15), 1.50, None, None)
    ])
    result = _transform(raw, "yfinance")
    assert result["knowledge_date"][0] == date(2024, 3, 15)
    assert result["knowledge_date_estimated"][0] is False


def test_knowledge_date_equals_ex_date_when_announce_missing():
    raw = _make_raw_frame([
        ("AOT", "SPLIT", date(2024, 5, 10), None, None, 1.0, 5.0)
    ])
    result = _transform(raw, "yfinance")
    assert result["knowledge_date"][0] == date(2024, 5, 10)
    assert result["knowledge_date_estimated"][0] is True


def test_knowledge_date_estimated_false_for_all_with_announce():
    raw = _make_raw_frame([
        ("PTT", "CASH_DIV", date(2024, 4, 25), date(2024, 3, 15), 1.50, None, None),
        ("KTB", "STOCK_DIV", date(2024, 6, 1), date(2024, 4, 20), None, None, None),
        ("MINT", "RIGHTS", date(2024, 7, 15), date(2024, 6, 1), 1.25, None, None),
    ])
    result = _transform(raw, "manual")
    assert result["knowledge_date_estimated"].to_list() == [False, False, False]


def test_knowledge_date_estimated_true_for_all_without_announce():
    raw = _make_raw_frame([
        ("AOT",  "SPLIT",         date(2024, 5, 10), None, None, 1.0,  5.0),
        ("TMB",  "REVERSE_SPLIT", date(2023, 8, 1),  None, None, 10.0, 1.0),
    ])
    result = _transform(raw, "yfinance")
    assert result["knowledge_date_estimated"].to_list() == [True, True]


# ── Action types ──────────────────────────────────────────────────────────────

def test_all_action_types_pass_transform():
    raw = _make_raw_frame()
    result = _transform(raw, "manual")
    loaded_types = set(result["action_type"].to_list())
    expected = {"CASH_DIV", "SPLIT", "REVERSE_SPLIT", "STOCK_DIV", "RIGHTS", "PAR_CHANGE"}
    assert loaded_types == expected


# ── Split ratio preservation ──────────────────────────────────────────────────

def test_split_ratio_preserved():
    raw = _make_raw_frame([
        ("AOT", "SPLIT", date(2024, 5, 10), None, None, 1.0, 5.0)
    ])
    result = _transform(raw, "yfinance")
    assert float(result["ratio_from"][0]) == pytest.approx(1.0)
    assert float(result["ratio_to"][0]) == pytest.approx(5.0)


def test_reverse_split_ratio_preserved():
    raw = _make_raw_frame([
        ("TMB", "REVERSE_SPLIT", date(2023, 8, 1), None, None, 10.0, 1.0)
    ])
    result = _transform(raw, "yfinance")
    assert float(result["ratio_from"][0]) == pytest.approx(10.0)
    assert float(result["ratio_to"][0]) == pytest.approx(1.0)


# ── Dividend value ────────────────────────────────────────────────────────────

def test_cash_div_value_preserved():
    raw = _make_raw_frame([
        ("PTT", "CASH_DIV", date(2024, 4, 25), date(2024, 3, 15), 1.50, None, None)
    ])
    result = _transform(raw, "yfinance")
    assert float(result["value"][0]) == pytest.approx(1.50)


# ── Load idempotency ──────────────────────────────────────────────────────────

def test_load_idempotent(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)

    raw = _make_raw_frame()
    frame = _transform(raw, "manual")
    start = min(r[2] for r in _ACTIONS)
    end = max(r[2] for r in _ACTIONS)

    with get_connection(db, read_only=False) as conn:
        _load(conn, frame, start, end)
        _load(conn, frame, start, end)  # must be idempotent
        count = conn.execute("SELECT count(*) FROM fact_corporate_action").fetchone()[0]

    assert count == len(_ACTIONS)


def test_load_replaces_value_on_rerun(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)

    raw_v1 = _make_raw_frame([
        ("PTT", "CASH_DIV", date(2024, 4, 25), date(2024, 3, 15), 1.50, None, None)
    ])
    raw_v2 = _make_raw_frame([
        ("PTT", "CASH_DIV", date(2024, 4, 25), date(2024, 3, 20), 1.75, None, None)
    ])

    with get_connection(db, read_only=False) as conn:
        _load(conn, _transform(raw_v1, "manual"), date(2024, 4, 1), date(2024, 4, 30))

    with get_connection(db, read_only=False) as conn:
        _load(conn, _transform(raw_v2, "manual"), date(2024, 4, 1), date(2024, 4, 30))
        val = conn.execute(
            "SELECT value FROM fact_corporate_action WHERE symbol='PTT'"
        ).fetchone()[0]

    assert float(val) == pytest.approx(1.75)


# ── ingest_corporate_actions_from_frame ───────────────────────────────────────

def test_ingest_from_frame_writes_all_rows(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)

    raw = _make_raw_frame()
    with get_connection(db, read_only=False) as conn:
        rows = ingest_corporate_actions_from_frame(raw, conn, source_id="manual")

    assert rows == len(_ACTIONS)


def test_ingest_from_frame_empty_returns_zero(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)

    empty = pl.DataFrame(
        schema={
            "symbol": pl.Utf8, "action_type": pl.Utf8,
            "ex_date": pl.Date, "announce_date": pl.Date,
        }
    )
    with get_connection(db, read_only=False) as conn:
        rows = ingest_corporate_actions_from_frame(empty, conn)

    assert rows == 0
