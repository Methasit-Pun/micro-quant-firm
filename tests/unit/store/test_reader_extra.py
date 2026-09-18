"""Coverage for AsOfReader methods not exercised by the adjustment golden tests
(investor_flows, announcements, trading_days, snapshot_hash) — NFR5 targets data/store."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from mqf.data.store.reader import DuckDBAsOfReader
from mqf.data.store.schema import create_store, get_connection


def _store(tmp_path: Path) -> Path:
    db = tmp_path / "reader_extra.duckdb"
    create_store(db)
    with get_connection(db, read_only=False) as conn:
        conn.execute(
            "INSERT INTO fact_investor_flow "
            "(trade_date, investor_type, buy_value_thb, sell_value_thb, net_value_thb, market, "
            " knowledge_date, ingested_at) "
            "VALUES ('2024-01-02', 'FOREIGN', 1000, 900, 100, 'SET', '2024-01-02', '2024-01-02')"
        )
        conn.execute(
            "INSERT INTO fact_announcement "
            "(announcement_id, symbol, published_at, category, title_en, knowledge_date, "
            " ingested_at) "
            "VALUES ('A1', 'PTT', '2024-01-03 09:00:00', 'GEN', 'Test notice', '2024-01-03', "
            " '2024-01-03 09:00:00')"
        )
        conn.execute(
            "INSERT INTO fact_announcement "
            "(announcement_id, symbol, published_at, category, title_en, knowledge_date, "
            " ingested_at) "
            "VALUES ('A2', 'AOT', '2024-01-04 09:00:00', 'GEN', 'Other notice', '2024-01-04', "
            " '2024-01-04 09:00:00')"
        )
        for day in range(1, 6):
            d = date(2024, 1, day)
            conn.execute(
                "INSERT INTO dim_trading_calendar (calendar_date, is_trading_day, session) "
                "VALUES (?, ?, 'FULL')",
                [d, day != 3],
            )
    return db


def test_investor_flows_filters_by_as_of(tmp_path: Path) -> None:
    reader = DuckDBAsOfReader(_store(tmp_path), read_only=True)
    before = reader.investor_flows(date(2024, 1, 1), date(2024, 1, 5), as_of=date(2024, 1, 1))
    assert before.height == 0
    after = reader.investor_flows(date(2024, 1, 1), date(2024, 1, 5), as_of=date(2024, 1, 2))
    assert after.height == 1
    assert after["investor_type"][0] == "FOREIGN"


def test_announcements_all_symbols(tmp_path: Path) -> None:
    reader = DuckDBAsOfReader(_store(tmp_path), read_only=True)
    df = reader.announcements(None, date(2024, 1, 1), date(2024, 1, 5), as_of=date(2024, 1, 5))
    assert df.height == 2


def test_announcements_filtered_by_symbol(tmp_path: Path) -> None:
    reader = DuckDBAsOfReader(_store(tmp_path), read_only=True)
    df = reader.announcements(["PTT"], date(2024, 1, 1), date(2024, 1, 5), as_of=date(2024, 1, 5))
    assert df.height == 1
    assert df["symbol"][0] == "PTT"


def test_announcements_respects_as_of(tmp_path: Path) -> None:
    reader = DuckDBAsOfReader(_store(tmp_path), read_only=True)
    df = reader.announcements(None, date(2024, 1, 1), date(2024, 1, 5), as_of=date(2024, 1, 3))
    assert df.height == 1
    assert df["announcement_id"][0] == "A1"


def test_trading_days_excludes_non_trading_and_uses_calendar_not_prices(tmp_path: Path) -> None:
    reader = DuckDBAsOfReader(_store(tmp_path), read_only=True)
    days = reader.trading_days(date(2024, 1, 1), date(2024, 1, 5))
    assert date(2024, 1, 3) not in days
    assert len(days) == 4


def _add_index_row(
    db: Path, index_name: str, symbol: str, effective_from: str, effective_to: str | None = None
) -> None:
    with get_connection(db, read_only=False) as conn:
        conn.execute(
            "INSERT INTO fact_index_membership "
            "(index_name, symbol, effective_from, effective_to, knowledge_date, ingested_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [index_name, symbol, effective_from, effective_to, effective_from, "2024-01-01"],
        )


def test_index_membership_includes_member_within_window(tmp_path: Path) -> None:
    db = _store(tmp_path)
    _add_index_row(db, "SET50", "PTT", "2020-01-01", "2025-01-01")
    reader = DuckDBAsOfReader(db, read_only=True)
    assert reader.index_membership("SET50", date(2024, 1, 1)) == frozenset({"PTT"})


def test_index_membership_excludes_before_effective_from(tmp_path: Path) -> None:
    db = _store(tmp_path)
    _add_index_row(db, "SET50", "PTT", "2020-01-01")
    reader = DuckDBAsOfReader(db, read_only=True)
    assert reader.index_membership("SET50", date(2019, 1, 1)) == frozenset()


def test_index_membership_excludes_after_effective_to(tmp_path: Path) -> None:
    db = _store(tmp_path)
    _add_index_row(db, "SET50", "PTT", "2020-01-01", "2022-01-01")
    reader = DuckDBAsOfReader(db, read_only=True)
    assert reader.index_membership("SET50", date(2023, 1, 1)) == frozenset()


def test_index_membership_no_data_returns_empty_not_unconstrained(tmp_path: Path) -> None:
    reader = DuckDBAsOfReader(_store(tmp_path), read_only=True)
    assert reader.index_membership("SET50", date(2024, 1, 1)) == frozenset()


def test_snapshot_hash_reflects_store_content(tmp_path: Path) -> None:
    reader = DuckDBAsOfReader(_store(tmp_path), read_only=True)
    h1 = reader.snapshot_hash()

    db2 = tmp_path / "empty.duckdb"
    create_store(db2)
    h2 = DuckDBAsOfReader(db2, read_only=True).snapshot_hash()

    assert h1 != h2
