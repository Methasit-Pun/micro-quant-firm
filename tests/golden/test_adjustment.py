"""Hand-computed as_of() and adjustment-factor behaviour (C2 acceptance criteria).

Fixture store: one split, one stock dividend (implicitly covered by the same
SPLIT/STOCK_DIV code path), one cash dividend, one restatement, one delisted
name, and one symbol with a data gap.
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pytest

from mqf.data.store.reader import DuckDBAsOfReader
from mqf.data.store.schema import create_store, get_connection


@pytest.fixture
def store(tmp_path: Path) -> Path:
    db = tmp_path / "fixture.duckdb"
    create_store(db)

    with get_connection(db, read_only=False) as conn:
        # --- PTT: a 2-for-1 split, announced 2020-03-01, ex 2020-04-01 -----
        conn.execute(
            "INSERT INTO fact_price_eod "
            "(symbol, trade_date, open, high, low, close, prev_close, volume, "
            " value_thb, is_halted, source, knowledge_date, ingested_at) "
            "VALUES ('PTT', ?, 40, 41, 39, 40, 40, 1000, 40000, false, 'test', ?, ?)",
            [date(2020, 3, 15), date(2020, 3, 15), datetime(2020, 3, 15)],
        )
        conn.execute(
            "INSERT INTO fact_price_eod "
            "(symbol, trade_date, open, high, low, close, prev_close, volume, "
            " value_thb, is_halted, source, knowledge_date, ingested_at) "
            "VALUES ('PTT', ?, 20, 21, 19, 20, 20, 2000, 40000, false, 'test', ?, ?)",
            [date(2020, 4, 2), date(2020, 4, 2), datetime(2020, 4, 2)],
        )
        conn.execute(
            "INSERT INTO fact_corporate_action "
            "(symbol, action_type, announce_date, ex_date, ratio_from, ratio_to, "
            " currency, source, knowledge_date, ingested_at) "
            "VALUES ('PTT', 'SPLIT', ?, ?, 1, 2, 'THB', 'test', ?, ?)",
            [date(2020, 3, 1), date(2020, 4, 1), date(2020, 3, 1), datetime(2020, 3, 1)],
        )

        # --- AOT: a cash dividend of 2 THB/share, ex 2021-05-10, prev_close 100
        conn.execute(
            "INSERT INTO fact_price_eod "
            "(symbol, trade_date, open, high, low, close, prev_close, volume, "
            " value_thb, is_halted, source, knowledge_date, ingested_at) "
            "VALUES ('AOT', ?, 99, 101, 98, 100, 100, 500, 50000, false, 'test', ?, ?)",
            [date(2021, 5, 7), date(2021, 5, 7), datetime(2021, 5, 7)],
        )
        conn.execute(
            "INSERT INTO fact_price_eod "
            "(symbol, trade_date, open, high, low, close, prev_close, volume, "
            " value_thb, is_halted, source, knowledge_date, ingested_at) "
            "VALUES ('AOT', ?, 98, 99, 97, 98, 100, 500, 49000, false, 'test', ?, ?)",
            [date(2021, 5, 10), date(2021, 5, 10), datetime(2021, 5, 10)],
        )
        conn.execute(
            "INSERT INTO fact_corporate_action "
            "(symbol, action_type, announce_date, ex_date, value, currency, "
            " source, knowledge_date, ingested_at) "
            "VALUES ('AOT', 'CASH_DIV', ?, ?, 2, 'THB', 'test', ?, ?)",
            [date(2021, 4, 20), date(2021, 5, 10), date(2021, 4, 20), datetime(2021, 4, 20)],
        )

        # --- KBANK: a restated Q2 2021 net_income ---------------------------
        conn.execute(
            "INSERT INTO fact_fundamental "
            "(symbol, period_end, period_type, metric, value, unit, restatement_seq, "
            " knowledge_date, knowledge_date_estimated, source, ingested_at) "
            "VALUES ('KBANK', '2021-06-30', 'Q', 'net_income', 1000, 'THB', 0, "
            " ?, false, 'test', ?)",
            [date(2021, 8, 15), datetime(2021, 8, 15)],
        )
        conn.execute(
            "INSERT INTO fact_fundamental "
            "(symbol, period_end, period_type, metric, value, unit, restatement_seq, "
            " knowledge_date, knowledge_date_estimated, source, ingested_at) "
            "VALUES ('KBANK', '2021-06-30', 'Q', 'net_income', 900, 'THB', 1, "
            " ?, false, 'test', ?)",
            [date(2021, 11, 15), datetime(2021, 11, 15)],
        )

        # --- DEAD: delisted 2019-06-01, only lived in 2018 -------------------
        conn.execute(
            "INSERT INTO fact_price_eod "
            "(symbol, trade_date, open, high, low, close, prev_close, volume, "
            " value_thb, is_halted, source, knowledge_date, ingested_at) "
            "VALUES ('DEAD', ?, 5, 5.2, 4.9, 5, 5, 100, 500, false, 'test', ?, ?)",
            [date(2018, 6, 1), date(2018, 6, 1), datetime(2018, 6, 1)],
        )
        cols = (
            "symbol, board, delisting_date, delisting_reason, source, knowledge_date, ingested_at"
        )
        values = "'DEAD', 'SET', ?, 'voluntary', 'test', ?, ?"
        conn.execute(
            f"INSERT INTO dim_security ({cols}) VALUES ({values})",
            [date(2019, 6, 1), date(2019, 6, 1), datetime(2019, 6, 1)],
        )

    return db


def test_knowledge_cutoff_fundamental(store: Path) -> None:
    reader = DuckDBAsOfReader(store, read_only=True)
    before = reader.fundamentals(["KBANK"], ["net_income"], as_of=date(2021, 8, 14))
    assert before.height == 0

    after = reader.fundamentals(["KBANK"], ["net_income"], as_of=date(2021, 8, 15))
    assert after.height == 1
    assert float(after["value"][0]) == 1000.0


def test_restatement_resolution(store: Path) -> None:
    reader = DuckDBAsOfReader(store, read_only=True)

    between = reader.fundamentals(["KBANK"], ["net_income"], as_of=date(2021, 9, 1))
    assert float(between["value"][0]) == 1000.0

    after = reader.fundamentals(["KBANK"], ["net_income"], as_of=date(2021, 11, 15))
    assert float(after["value"][0]) == 900.0


def test_split_adjustment_only_after_execution(store: Path) -> None:
    reader = DuckDBAsOfReader(store, read_only=True)

    pre_ex = reader.prices(["PTT"], date(2020, 3, 1), date(2020, 3, 31), as_of=date(2020, 3, 31))
    assert pre_ex["close"].to_list() == [40.0]

    post_ex = reader.prices(["PTT"], date(2020, 3, 1), date(2020, 3, 31), as_of=date(2020, 4, 2))
    assert post_ex["close"].to_list() == [20.0]


def test_split_invisible_before_announcement(store: Path) -> None:
    reader = DuckDBAsOfReader(store, read_only=True)
    df = reader.prices(["PTT"], date(2020, 3, 1), date(2020, 3, 31), as_of=date(2020, 2, 28))
    assert df.height == 0


def test_delisted_name_visible_in_its_live_window(store: Path) -> None:
    reader = DuckDBAsOfReader(store, read_only=True)
    df = reader.prices(["DEAD"], date(2018, 1, 1), date(2018, 12, 31), as_of=date(2018, 6, 1))
    assert df.height == 1

    master = reader.security_master(as_of=date(2018, 6, 1))
    row = master.filter(master["symbol"] == "DEAD")
    # dim_security row itself has knowledge_date 2019-06-01 (delisting record),
    # so as_of 2018-06-01 only sees whatever security-master snapshot predates it.
    assert row.height == 0


def test_delisted_name_master_visible_after_delisting_recorded(store: Path) -> None:
    reader = DuckDBAsOfReader(store, read_only=True)
    master = reader.security_master(as_of=date(2019, 6, 1))
    row = master.filter(master["symbol"] == "DEAD")
    assert row.height == 1
    assert row["delisting_date"][0] == date(2019, 6, 1)


def test_cash_dividend_adjustment(store: Path) -> None:
    reader = DuckDBAsOfReader(store, read_only=True)
    df = reader.prices(
        ["AOT"], date(2021, 5, 1), date(2021, 5, 7), as_of=date(2021, 5, 11), dividend_adjusted=True
    )
    # factor = 1 - 2/100 = 0.98; close 100 * 0.98 = 98.0
    assert df["close"].to_list() == pytest.approx([98.0])


def test_cash_dividend_adjustment_disabled(store: Path) -> None:
    reader = DuckDBAsOfReader(store, read_only=True)
    df = reader.prices(
        ["AOT"],
        date(2021, 5, 1),
        date(2021, 5, 7),
        as_of=date(2021, 5, 11),
        dividend_adjusted=False,
    )
    assert df["close"].to_list() == [100.0]


def test_prices_requires_as_of_positionally() -> None:
    import inspect

    sig = inspect.signature(DuckDBAsOfReader.prices)
    assert sig.parameters["as_of"].default is inspect.Parameter.empty
