"""Tests for index membership ingest (B8) — PRD Q2 survivorship mitigation."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl
import pytest

from mqf.data.ingest.index_membership import (
    _find_latest_csv,
    _normalise_csv_columns,
    _transform_frame,
    ingest_index_membership,
    ingest_index_membership_from_frame,
)
from mqf.data.store.reader import DuckDBAsOfReader
from mqf.data.store.schema import create_store, get_connection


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


# ── _find_latest_csv ─────────────────────────────────────────────────────────

def _cfg(tmp_path: Path, **overrides):
    from mqf.config import load_config

    base = {"paths": {"store": str(tmp_path / "store.duckdb"), "lake": str(tmp_path / "lake")}}
    base.update(overrides)
    return load_config(overrides=base)


def test_find_latest_csv_returns_none_when_dir_missing(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    assert _find_latest_csv(cfg) is None


def test_find_latest_csv_returns_newest_by_name(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    csv_dir = cfg.paths.lake / "csv_import" / "index_membership"
    csv_dir.mkdir(parents=True)
    (csv_dir / "2024-01-01.csv").write_text("a\n1\n")
    (csv_dir / "2024-02-01.csv").write_text("a\n1\n")
    assert _find_latest_csv(cfg).name == "2024-02-01.csv"


# ── ingest_index_membership (end-to-end) ────────────────────────────────────

def _write_membership_csv(cfg, tmp_path: Path) -> Path:
    csv_dir = cfg.paths.lake / "csv_import" / "index_membership"
    csv_dir.mkdir(parents=True, exist_ok=True)
    csv_path = csv_dir / "membership.csv"
    csv_path.write_text(
        "index_name,symbol,effective_from\nSET50,PTT,2020-01-01\nSET50,AOT,2021-01-01\n"
    )
    return csv_path


def test_ingest_index_membership_no_csv_returns_empty_result(tmp_path: Path) -> None:
    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)
    with get_connection(db, read_only=False) as conn:
        result = ingest_index_membership(cfg, conn)
    assert result.rows_written == 0
    assert result.date_start is None


def test_ingest_index_membership_dry_run_writes_nothing(tmp_path: Path) -> None:
    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)
    _write_membership_csv(cfg, tmp_path)
    with get_connection(db, read_only=False) as conn:
        result = ingest_index_membership(cfg, conn, dry_run=True)
        count = conn.execute("SELECT count(*) FROM fact_index_membership").fetchone()[0]
    assert result.dry_run is True
    assert result.rows_written == 0
    assert result.symbols_fetched == ["PTT", "AOT"]
    assert count == 0


def test_ingest_index_membership_full_flow_writes_rows(tmp_path: Path) -> None:
    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)
    _write_membership_csv(cfg, tmp_path)
    with get_connection(db, read_only=False) as conn:
        result = ingest_index_membership(cfg, conn, knowledge_date=date(2024, 1, 1))
        status = conn.execute(
            "SELECT status FROM meta_ingest_run ORDER BY started_at DESC LIMIT 1"
        ).fetchone()[0]

    assert result.rows_written == 2
    assert status == "completed"


def test_ingest_index_membership_writes_parquet_to_lake(tmp_path: Path) -> None:
    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)
    _write_membership_csv(cfg, tmp_path)
    with get_connection(db, read_only=False) as conn:
        ingest_index_membership(cfg, conn, knowledge_date=date(2024, 1, 1))

    parquet_files = list((cfg.paths.lake / "csv_import" / "index_membership").rglob("*.parquet"))
    assert len(parquet_files) == 1


def test_ingest_index_membership_uses_explicit_csv_path(tmp_path: Path) -> None:
    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)
    csv_path = tmp_path / "custom.csv"
    csv_path.write_text("index_name,symbol,effective_from\nSET100,CPALL,2022-06-01\n")
    with get_connection(db, read_only=False) as conn:
        result = ingest_index_membership(
            cfg, conn, csv_path=csv_path, knowledge_date=date(2024, 1, 1)
        )
    assert result.rows_written == 1
    assert result.symbols_fetched == ["CPALL"]


def test_ingest_index_membership_failure_marks_run_failed(tmp_path: Path) -> None:
    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)
    bad_csv = tmp_path / "bad.csv"
    bad_csv.write_text("symbol,effective_from\nPTT,2020-01-01\n")  # missing index_name
    with get_connection(db, read_only=False) as conn:
        with pytest.raises(ValueError, match="missing required columns"):
            ingest_index_membership(cfg, conn, csv_path=bad_csv)
        status = conn.execute(
            "SELECT status FROM meta_ingest_run ORDER BY started_at DESC LIMIT 1"
        ).fetchone()[0]
    assert status == "failed"
