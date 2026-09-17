"""A deliberately corrupted fixture store exercising every Q-0xx check."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pytest

from mqf.data.store.schema import create_store, get_connection


def _security(
    conn,
    symbol: str,
    *,
    listing_date: date,
    delisting_date: date | None = None,
    delisting_reason: str | None = None,
    knowledge_date: date,
) -> None:
    cols = (
        "symbol, board, listing_date, delisting_date, delisting_reason, source, "
        "knowledge_date, ingested_at"
    )
    conn.execute(
        f"INSERT INTO dim_security ({cols}) VALUES (?, 'SET', ?, ?, ?, 'test', ?, ?)",
        [
            symbol,
            listing_date,
            delisting_date,
            delisting_reason,
            knowledge_date,
            datetime.combine(knowledge_date, datetime.min.time()),
        ],
    )


def _price(
    conn,
    symbol: str,
    trade_date: date,
    *,
    open_: float = 10,
    high: float = 11,
    low: float = 9,
    close: float = 10,
    prev_close: float = 10,
    volume: int = 1000,
    value_thb: float = 10000,
    is_halted: bool = False,
    source: str = "test",
    knowledge_date: date | None = None,
) -> None:
    conn.execute(
        "INSERT INTO fact_price_eod "
        "(symbol, trade_date, open, high, low, close, prev_close, volume, value_thb, "
        " is_halted, source, knowledge_date, ingested_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            symbol,
            trade_date,
            open_,
            high,
            low,
            close,
            prev_close,
            volume,
            value_thb,
            is_halted,
            source,
            knowledge_date or trade_date,
            datetime.combine(knowledge_date or trade_date, datetime.min.time()),
        ],
    )


@pytest.fixture
def corrupted_store(tmp_path: Path) -> Path:
    db = tmp_path / "corrupted.duckdb"
    create_store(db)

    with get_connection(db, read_only=False) as conn:
        # Trading calendar: every day Jan 1-10 2024 is a trading day.
        for day in range(1, 11):
            d = date(2024, 1, day)
            conn.execute(
                "INSERT INTO dim_trading_calendar (calendar_date, is_trading_day, session) "
                "VALUES (?, true, 'FULL')",
                [d],
            )

        # GOOD: a clean, fully-covered symbol, listed for the whole window.
        _security(conn, "GOOD", listing_date=date(2023, 1, 1), knowledge_date=date(2023, 1, 1))
        for day in range(1, 11):
            _price(conn, "GOOD", date(2024, 1, day))

        # DELISTED: legitimately delisted before the window closes — feeds Q-012 positively.
        _security(
            conn,
            "DEAD",
            listing_date=date(2020, 1, 1),
            delisting_date=date(2023, 12, 31),
            delisting_reason="voluntary",
            knowledge_date=date(2023, 12, 31),
        )

        # Q-001: GAP misses 2024-01-05 entirely.
        _security(conn, "GAP", listing_date=date(2023, 1, 1), knowledge_date=date(2023, 1, 1))
        for day in range(1, 11):
            if day == 5:
                continue
            _price(conn, "GAP", date(2024, 1, day))

        # Q-002: OHLC sanity violation (close outside [low, high]).
        _security(conn, "BADOHLC", listing_date=date(2023, 1, 1), knowledge_date=date(2023, 1, 1))
        _price(conn, "BADOHLC", date(2024, 1, 1), low=9, high=11, close=50)

        # Q-003: extreme move with no corp action or halt.
        _security(conn, "JUMPY", listing_date=date(2023, 1, 1), knowledge_date=date(2023, 1, 1))
        _price(conn, "JUMPY", date(2024, 1, 1), prev_close=10, close=20)

        # Q-004: duplicate PK on fact_announcement (no PK enforcement concern; distinct table).
        conn.execute(
            "CREATE TABLE fact_dup_scratch (symbol VARCHAR, trade_date DATE)"
        )  # exercised directly in the unit test, not via build_checks

        # Q-005: price after delisting_date.
        _security(
            conn,
            "EXPIRED",
            listing_date=date(2020, 1, 1),
            delisting_date=date(2024, 1, 3),
            knowledge_date=date(2024, 1, 3),
        )
        _price(conn, "EXPIRED", date(2024, 1, 5))

        # Q-006: symbol in prices missing from dim_security entirely.
        _price(conn, "GHOST", date(2024, 1, 1))

        # Q-007: investor flow doesn't reconcile.
        conn.execute(
            "INSERT INTO fact_investor_flow "
            "(trade_date, investor_type, buy_value_thb, sell_value_thb, net_value_thb, market, "
            " knowledge_date, ingested_at) "
            "VALUES (?, 'FOREIGN', 1000, 400, 600, 'SET', ?, ?)",
            [date(2024, 1, 1), date(2024, 1, 1), datetime(2024, 1, 1)],
        )

        # Q-008: fundamental with knowledge_date_estimated.
        conn.execute(
            "INSERT INTO fact_fundamental "
            "(symbol, period_end, period_type, metric, value, unit, restatement_seq, "
            " knowledge_date, knowledge_date_estimated, source, ingested_at) "
            "VALUES ('GOOD', '2023-12-31', 'FY', 'revenue', 1000, 'THB', 0, ?, true, 'test', ?)",
            [date(2024, 2, 15), datetime(2024, 2, 15)],
        )

        # Q-013: split with no matching price movement.
        _security(conn, "NOSPLIT", listing_date=date(2023, 1, 1), knowledge_date=date(2023, 1, 1))
        _price(conn, "NOSPLIT", date(2024, 1, 1), close=40, prev_close=40)
        _price(conn, "NOSPLIT", date(2024, 1, 2), close=40, prev_close=40)  # should have halved
        conn.execute(
            "INSERT INTO fact_corporate_action "
            "(symbol, action_type, announce_date, ex_date, ratio_from, ratio_to, currency, "
            " source, knowledge_date, ingested_at) "
            "VALUES ('NOSPLIT', 'SPLIT', ?, ?, 1, 2, 'THB', 'test', ?, ?)",
            [date(2023, 12, 1), date(2024, 1, 2), date(2023, 12, 1), datetime(2023, 12, 1)],
        )

        # Q-014: zero volume, not halted.
        _security(conn, "NOVOL", listing_date=date(2023, 1, 1), knowledge_date=date(2023, 1, 1))
        _price(conn, "NOVOL", date(2024, 1, 1), volume=0, is_halted=False)

    return db
