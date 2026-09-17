"""Fixture store for universe builder tests: a liquid name, a delisted name that
was liquid while alive, a too-recent listing, an illiquid name, and a penny stock.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from mqf.data.store.schema import create_store, get_connection

_LISTED_2015 = date(2015, 1, 1)


def _security(
    conn: object,
    symbol: str,
    *,
    listing_date: date,
    delisting_date: date | None = None,
    knowledge_date: date,
) -> None:
    cols = "symbol, board, listing_date, delisting_date, source, knowledge_date, ingested_at"
    conn.execute(  # type: ignore[attr-defined]
        f"INSERT INTO dim_security ({cols}) VALUES (?, 'SET', ?, ?, 'test', ?, ?)",
        [
            symbol,
            listing_date,
            delisting_date,
            knowledge_date,
            datetime.combine(knowledge_date, datetime.min.time()),
        ],
    )


def _daily_prices(
    conn: object, symbol: str, start: date, n_days: int, *, close: float, volume: int
) -> None:
    cols = (
        "symbol, trade_date, open, high, low, close, prev_close, volume, value_thb, "
        "is_halted, source, knowledge_date, ingested_at"
    )
    values = "?, ?, ?, ?, ?, ?, ?, ?, ?, false, 'test', ?, ?"
    for i in range(n_days):
        d = start + timedelta(days=i)
        conn.execute(  # type: ignore[attr-defined]
            f"INSERT INTO fact_price_eod ({cols}) VALUES ({values})",
            [
                symbol,
                d,
                close,
                close * 1.01,
                close * 0.99,
                close,
                close,
                volume,
                close * volume,
                d,
                datetime.combine(d, datetime.min.time()),
            ],
        )


@pytest.fixture
def universe_store(tmp_path: Path) -> Path:
    db = tmp_path / "universe.duckdb"
    create_store(db)

    with get_connection(db, read_only=False) as conn:
        for i in range((date(2024, 3, 1) - date(2024, 1, 1)).days + 1):
            d = date(2024, 1, 1) + timedelta(days=i)
            if d.weekday() >= 5:
                continue
            conn.execute(
                "INSERT INTO dim_trading_calendar (calendar_date, is_trading_day, session) "
                "VALUES (?, true, 'FULL')",
                [d],
            )

        # LIQUID: listed since 2015, plenty of history and ADV, in the 2024 window.
        _security(conn, "LIQUID", listing_date=_LISTED_2015, knowledge_date=_LISTED_2015)
        _daily_prices(
            conn, "LIQUID", date(2024, 1, 1), 40, close=50, volume=200_000
        )  # 10M THB/day ADV

        # DEAD: listed 2015, delisted 2019 - liquid while alive.
        # Two dim_security rows (listing, then a later delisting update) so
        # the PIT master snapshot is correct on both sides of the event.
        _security(conn, "DEAD", listing_date=_LISTED_2015, knowledge_date=_LISTED_2015)
        _security(
            conn,
            "DEAD",
            listing_date=_LISTED_2015,
            delisting_date=date(2019, 1, 1),
            knowledge_date=date(2019, 1, 1),
        )
        _daily_prices(
            conn, "DEAD", date(2018, 5, 1), 40, close=30, volume=200_000
        )  # 6M THB/day ADV

        # NEW: listed only 30 days before the query date - fails min_listing_days.
        _security(conn, "NEW", listing_date=date(2024, 1, 20), knowledge_date=date(2024, 1, 20))
        _daily_prices(conn, "NEW", date(2024, 1, 20), 20, close=50, volume=200_000)

        # ILLIQUID: long history but tiny daily traded value.
        _security(conn, "ILLIQUID", listing_date=_LISTED_2015, knowledge_date=_LISTED_2015)
        _daily_prices(
            conn, "ILLIQUID", date(2024, 1, 1), 40, close=20, volume=100
        )  # 2,000 THB/day ADV

        # PENNY: below min_price_thb.
        _security(conn, "PENNY", listing_date=_LISTED_2015, knowledge_date=_LISTED_2015)
        _daily_prices(conn, "PENNY", date(2024, 1, 1), 40, close=0.5, volume=1_000_000)

        # EXPENSIVE: long history, liquid, but priced above the affordability ceiling.
        _security(conn, "EXPENSIVE", listing_date=_LISTED_2015, knowledge_date=_LISTED_2015)
        _daily_prices(conn, "EXPENSIVE", date(2024, 1, 1), 40, close=900, volume=200_000)

    return db
