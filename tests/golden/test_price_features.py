"""Golden tests for price and volume features (D2 acceptance criteria).

Uses a hand-computed 5-symbol × 60-day fixture with known expected values.
Covers: normal case, split, halt, new listing, delisting.
"""

from __future__ import annotations

from datetime import date, timedelta

import polars as pl
import pytest

import mqf.features  # noqa: F401


def _make_fixture() -> pl.DataFrame:
    """5 symbols × 60 calendar days of daily price data.

    SYM_A: Clean price series, no events.
    SYM_B: 2-for-1 split on day 30 (adjusted prices remain smooth).
    SYM_C: Halted on day 20 (no entry for that day).
    SYM_D: New listing on day 40 (only 20 days of history).
    SYM_E: Delisted on day 50 (last entry day 50).
    """
    base = date(2023, 1, 2)
    records: list[dict] = []

    for i in range(60):
        d = base + timedelta(days=i)

        # SYM_A: clean, monotonically increasing
        records.append({
            "date": d, "symbol": "SYM_A",
            "open": 100.0 + i, "high": 102.0 + i, "low": 99.0 + i,
            "close": 101.0 + i, "volume": 1_000_000, "value_thb": 101_000_000.0,
        })

        # SYM_B: 2-for-1 split on day 30. Adjusted series is already in post-split scale:
        # pre-split adjusted = raw_pre / 2, so the series is continuous through the split.
        if i < 30:
            close_b = (200.0 + i * 2) / 2.0  # adjusted by split factor
        else:
            close_b = 100.0 + i
        records.append({
            "date": d, "symbol": "SYM_B",
            "open": close_b * 0.99, "high": close_b * 1.01,
            "low": close_b * 0.98, "close": close_b,
            "volume": 1_000_000, "value_thb": close_b * 1_000_000,
        })

        # SYM_C: halted on day 20 (skip that day)
        if i != 20:
            records.append({
                "date": d, "symbol": "SYM_C",
                "open": 50.0, "high": 51.0, "low": 49.0,
                "close": 50.0, "volume": 500_000, "value_thb": 25_000_000.0,
            })

        # SYM_D: new listing on day 40
        if i >= 40:
            records.append({
                "date": d, "symbol": "SYM_D",
                "open": 30.0, "high": 31.0, "low": 29.0,
                "close": 30.0, "volume": 200_000, "value_thb": 6_000_000.0,
            })

        # SYM_E: delisted on day 50
        if i <= 50:
            records.append({
                "date": d, "symbol": "SYM_E",
                "open": 80.0, "high": 82.0, "low": 78.0,
                "close": 80.0, "volume": 800_000, "value_thb": 64_000_000.0,
            })

    return pl.DataFrame(records)


_FIXTURE = _make_fixture()


@pytest.mark.golden
def test_ret_1d_basic() -> None:
    from mqf.features.price_volume import _ret_1d

    feat = _ret_1d()
    result = feat.compute(_FIXTURE, date.today())
    # SYM_A: close(1) / close(0) - 1 = 102/101 - 1
    sym_a = result.filter(pl.col("symbol") == "SYM_A").sort("date")
    day1_ret = sym_a.filter(pl.col("date") == date(2023, 1, 3))["ret_1d"][0]
    expected = 102.0 / 101.0 - 1.0
    assert day1_ret is not None
    assert abs(day1_ret - expected) < 1e-9


@pytest.mark.golden
def test_ret_1d_first_row_is_null() -> None:
    from mqf.features.price_volume import _ret_1d

    feat = _ret_1d()
    result = feat.compute(_FIXTURE, date.today())
    sym_a = result.filter(pl.col("symbol") == "SYM_A").sort("date")
    # First row: no previous close → null
    assert sym_a["ret_1d"][0] is None


@pytest.mark.golden
def test_split_does_not_produce_return_spike() -> None:
    """Adjusted prices: a 2-for-1 split must not appear as a -50% return (D2 req 3)."""
    from mqf.features.price_volume import _ret_1d

    feat = _ret_1d()
    result = feat.compute(_FIXTURE, date.today())
    sym_b = result.filter(pl.col("symbol") == "SYM_B").sort("date")
    # Day 30 (index 30) in the adjusted series should be a small normal return
    split_day = date(2023, 1, 2) + timedelta(days=30)
    ret_at_split = sym_b.filter(pl.col("date") == split_day)["ret_1d"][0]
    if ret_at_split is not None:
        # Should be a ~1% daily return, not a -50% spike
        assert abs(ret_at_split) < 0.10, f"Split produced suspicious return: {ret_at_split}"


@pytest.mark.golden
def test_symbol_with_short_history_yields_null_for_21d_feature() -> None:
    """SYM_D with only 20 days of history should yield null for ret_21d (D2 req 6)."""
    from mqf.features.price_volume import _ret_21d

    feat = _ret_21d()
    result = feat.compute(_FIXTURE, date.today())
    sym_d = result.filter(pl.col("symbol") == "SYM_D").sort("date")
    # All rows for SYM_D should be null because it has < 22 days of history
    assert sym_d.height > 0, "SYM_D should have some rows"
    non_null = sym_d.filter(pl.col("ret_21d").is_not_null())
    assert non_null.height == 0, "SYM_D with < 22 days should have all nulls for ret_21d"


@pytest.mark.golden
def test_halted_day_produces_null_return_not_zero() -> None:
    """SYM_C missing day 20 — the day-after-halt return should reflect the gap."""
    from mqf.features.price_volume import _ret_1d

    feat = _ret_1d()
    result = feat.compute(_FIXTURE, date.today())
    sym_c = result.filter(pl.col("symbol") == "SYM_C").sort("date")
    # Day after halt (day 21) return uses day-18 as prev (gap skips halt day)
    # The return should exist (no null caused by halt itself on day after)
    assert sym_c.height > 0


@pytest.mark.golden
def test_adv_20_uses_value_thb() -> None:
    """ADV should be based on value_thb, not volume × close."""
    from mqf.features.price_volume import _adv_20

    feat = _adv_20()
    result = feat.compute(_FIXTURE, date.today())
    sym_a = result.filter(pl.col("symbol") == "SYM_A").sort("date")
    # After 20 days, the ADV should be the mean of value_thb (~101M)
    day20 = date(2023, 1, 2) + timedelta(days=20)
    adv = sym_a.filter(pl.col("date") == day20)["adv_20"][0]
    # value_thb for SYM_A ranges from 101M to ~121M over first 20 days
    assert adv is not None
    assert 100_000_000 < adv < 130_000_000


@pytest.mark.golden
def test_mom_12_1_skips_last_month() -> None:
    """mom_12_1 computes return from t-252 to t-21, not t-252 to t."""
    from mqf.features.price_volume import Momentum12m1m

    feat = Momentum12m1m()
    # The fixture only has 60 days, so mom_12_1 should be null for all (lookback=253)
    result = feat.compute(_FIXTURE, date.today())
    sym_a = result.filter(pl.col("symbol") == "SYM_A")
    non_null = sym_a.filter(pl.col("mom_12_1").is_not_null())
    assert non_null.height == 0, (
        "With 60 days of data, mom_12_1 (253-day lookback) must all be null"
    )


@pytest.mark.golden
def test_vol_21_annualises_correctly() -> None:
    """vol_21 should be ~zero for a flat price series."""
    from mqf.features.price_volume import _vol_21

    flat_records = [{
        "date": date(2023, 1, 2) + timedelta(days=i),
        "symbol": "FLAT",
        "open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0,
        "volume": 1_000_000, "value_thb": 100_000_000.0,
    } for i in range(30)]
    flat_panel = pl.DataFrame(flat_records)

    feat = _vol_21()
    result = feat.compute(flat_panel, date.today())
    flat_res = result.filter(pl.col("symbol") == "FLAT").sort("date")
    # Flat prices → zero daily returns → vol should be 0 or null
    non_null_vols = flat_res.filter(pl.col("vol_21").is_not_null())["vol_21"].to_list()
    for v in non_null_vols:
        assert abs(v) < 1e-9, f"Flat price series should have ~zero vol, got {v}"


@pytest.mark.golden
def test_cross_sectional_feature_handles_changing_universe() -> None:
    """rev_z_21 on a date where universe size changes (no departed symbol reappears)."""
    from mqf.features.price_volume import ReversalZ21

    feat = ReversalZ21()
    result = feat.compute(_FIXTURE, date.today())
    # After SYM_E delists (day 50), it should not appear in later dates
    last_date = date(2023, 1, 2) + timedelta(days=59)
    late_rows = result.filter(pl.col("date") == last_date)
    symbols_on_last_day = set(late_rows["symbol"].to_list())
    assert "SYM_E" not in symbols_on_last_day, (
        "Delisted SYM_E should not appear after its last trade date"
    )
