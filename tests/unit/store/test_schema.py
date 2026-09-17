"""Schema invariants, migration idempotency, snapshot hash stability (C1)."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from mqf.data.store.schema import (
    check_duplicates,
    create_store,
    current_schema_version,
    get_connection,
    migrate,
    tables_missing_bitemporal_columns,
)
from mqf.data.store.snapshot import compute_snapshot_hash


def test_create_store_applies_all_migrations(tmp_path: Path) -> None:
    db = tmp_path / "store.duckdb"
    create_store(db)
    assert current_schema_version(db) >= 1


def test_every_fact_table_has_knowledge_date_and_ingested_at(tmp_path: Path) -> None:
    db = tmp_path / "store.duckdb"
    create_store(db)
    with get_connection(db, read_only=True) as conn:
        missing = tables_missing_bitemporal_columns(conn)
    assert missing == {}


def test_recreate_on_populated_store_preserves_data(tmp_path: Path) -> None:
    db = tmp_path / "store.duckdb"
    create_store(db)
    with get_connection(db, read_only=False) as conn:
        conn.execute(
            "INSERT INTO dim_security (symbol, board, source, knowledge_date, ingested_at) "
            "VALUES ('PTT', 'SET', 'test', ?, ?)",
            [date(2020, 1, 1), datetime(2020, 1, 1)],
        )
    create_store(db)
    with get_connection(db, read_only=True) as conn:
        count = conn.execute("SELECT count(*) FROM dim_security").fetchone()[0]
    assert count == 1


def test_migrate_from_empty_and_from_version_both_reach_head(tmp_path: Path) -> None:
    db = tmp_path / "store.duckdb"
    result = migrate(db)
    head = result.to_version
    assert head >= 1

    db2 = tmp_path / "store2.duckdb"
    migrate(db2, target_version=head)
    assert current_schema_version(db2) == head


def test_snapshot_hash_independent_of_insertion_order(tmp_path: Path) -> None:
    db_a = tmp_path / "a.duckdb"
    db_b = tmp_path / "b.duckdb"
    create_store(db_a)
    create_store(db_b)

    rows = [
        ("PTT", date(2020, 1, 2), date(2020, 1, 2), datetime(2020, 1, 2)),
        ("AOT", date(2020, 1, 2), date(2020, 1, 2), datetime(2020, 1, 2)),
    ]

    cols = "symbol, trade_date, source, knowledge_date, ingested_at"
    with get_connection(db_a, read_only=False) as conn:
        for symbol, trade_date, kd, ia in rows:
            conn.execute(
                f"INSERT INTO fact_price_eod ({cols}) VALUES (?, ?, 'test', ?, ?)",
                [symbol, trade_date, kd, ia],
            )
    with get_connection(db_b, read_only=False) as conn:
        for symbol, trade_date, kd, ia in reversed(rows):
            conn.execute(
                f"INSERT INTO fact_price_eod ({cols}) VALUES (?, ?, 'test', ?, ?)",
                [symbol, trade_date, kd, ia],
            )

    with get_connection(db_a, read_only=True) as conn:
        hash_a = compute_snapshot_hash(conn).snapshot_hash
    with get_connection(db_b, read_only=True) as conn:
        hash_b = compute_snapshot_hash(conn).snapshot_hash

    assert hash_a == hash_b


def test_snapshot_hash_changes_when_a_row_is_added(tmp_path: Path) -> None:
    db = tmp_path / "store.duckdb"
    create_store(db)
    with get_connection(db, read_only=True) as conn:
        before = compute_snapshot_hash(conn).snapshot_hash

    with get_connection(db, read_only=False) as conn:
        conn.execute(
            "INSERT INTO fact_price_eod (symbol, trade_date, source, knowledge_date, ingested_at) "
            "VALUES ('PTT', ?, 'test', ?, ?)",
            [date(2020, 1, 2), date(2020, 1, 2), datetime(2020, 1, 2)],
        )

    with get_connection(db, read_only=True) as conn:
        after = compute_snapshot_hash(conn).snapshot_hash

    assert before != after


def test_check_duplicates_detects_duplicate_pk(tmp_path: Path) -> None:
    # check_duplicates is defense-in-depth for load paths that bypass DuckDB's
    # own PRIMARY KEY enforcement (e.g. bulk COPY); exercise it against a
    # constraint-free table so the duplicate rows can actually be written.
    db = tmp_path / "store.duckdb"
    create_store(db)
    with get_connection(db, read_only=False) as conn:
        conn.execute("CREATE TABLE fact_scratch (symbol VARCHAR, trade_date DATE)")
        for _ in range(2):
            conn.execute(
                "INSERT INTO fact_scratch (symbol, trade_date) VALUES ('PTT', ?)",
                [date(2020, 1, 2)],
            )
        dup_count = check_duplicates(conn, "fact_scratch", ["symbol", "trade_date"])
    assert dup_count == 1
