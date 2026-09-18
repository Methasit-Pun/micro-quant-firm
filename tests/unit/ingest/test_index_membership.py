"""Tests for index membership ingest (B8) — PRD Q2 survivorship mitigation."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl
import pytest

from mqf.data.ingest.index_membership import (
    _normalise_csv_columns,
    _transform_frame,
    ingest_index_membership_from_frame,
)
from mqf.data.store.reader import DuckDBAsOfReader
from mqf.data.store.schema import create_store


def _frame() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "index_name": ["SET50", "SET50"],
            "symbol": ["PTT", "AOT"],
            "effective_from": [date(2020, 1, 1), date(2021, 1, 1)],
            "effective_to": [None, None],
        }
    )


def test_ingest_from_frame_writes_all_rows(tmp_path: Path) -> None:
    db = tmp_path / "store.duckdb"
    create_store(db)
    from mqf.data.store.schema import get_connection

    with get_connection(db, read_only=False) as conn:
        rows = ingest_index_membership_from_frame(_frame(), conn, knowledge_date=date(2024, 1, 1))
    assert rows == 2

    reader = DuckDBAsOfReader(db, read_only=True)
    assert reader.index_membership("SET50", date(2024, 1, 1)) == frozenset({"PTT", "AOT"})


def test_ingest_from_frame_empty_returns_zero(tmp_path: Path) -> None:
    db = tmp_path / "store.duckdb"
    create_store(db)
    from mqf.data.store.schema import get_connection

    empty = pl.DataFrame(
        schema={
            "index_name": pl.Utf8, "symbol": pl.Utf8,
            "effective_from": pl.Date, "effective_to": pl.Date,
        }
    )
    with get_connection(db, read_only=False) as conn:
        rows = ingest_index_membership_from_frame(empty, conn)
    assert rows == 0


def test_normalise_csv_columns_requires_index_name_symbol_effective_from() -> None:
    df = pl.DataFrame({"symbol": ["PTT"], "effective_from": [date(2020, 1, 1)]})
    with pytest.raises(ValueError, match="missing required columns"):
        _normalise_csv_columns(df)


def test_transform_frame_defaults_missing_effective_to_to_null() -> None:
    df = pl.DataFrame(
        {"index_name": ["SET50"], "symbol": ["PTT"], "effective_from": [date(2020, 1, 1)]}
    )
    typed = _transform_frame(df, date(2024, 1, 1))
    assert typed["effective_to"][0] is None
