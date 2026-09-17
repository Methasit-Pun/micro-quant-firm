"""E2 golden tests: board lots, tick sizes, price bands, tradeability.

Boundary values are tested at exactly the boundary and at ±0.01 to catch
off-by-one errors in the tick table.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from mqf.config.schema import MarketConfig
from mqf.market.rules import (
    board_lot,
    daily_price_band,
    is_dynamic_band_active,
    is_tradeable,
    is_valid_tick,
    lots_affordable,
    round_to_tick,
    tick_size,
)
from mqf.market.types import MarketContext, PriceBar, Side, TradeabilityResult

_CFG = MarketConfig.model_validate({
    "board_lot_size": 100,
    "tick_table": [
        {"below_thb": "2", "tick_thb": "0.01"},
        {"below_thb": "5", "tick_thb": "0.02"},
        {"below_thb": "10", "tick_thb": "0.05"},
        {"below_thb": "25", "tick_thb": "0.10"},
        {"below_thb": "100", "tick_thb": "0.25"},
        {"below_thb": "200", "tick_thb": "0.50"},
        {"below_thb": "400", "tick_thb": "1.00"},
        {"below_thb": "999999", "tick_thb": "2.00"},
    ],
    "price_band_pct": "0.30",
    "dynamic_band_pct": "0.10",
    "dynamic_band_effective_date": "2023-01-01",
    "dynamic_band_cooling_days": 1,
    "source_note": "test fixture",
    "verified_on": "2026-01-01",
})

_D = date(2024, 1, 2)


def _ctx(halted=(), listed=None, trading_days=()) -> MarketContext:
    syms = listed if listed is not None else frozenset(["AAA", "BBB"])
    return MarketContext(
        trade_date=_D,
        prev_close={},
        bars={},
        halted=frozenset(halted),
        adv_20={},
        sector={},
        listed=frozenset(syms),
        trading_days=frozenset(trading_days),
    )


# ── Tick size table — every boundary ─────────────────────────────────────────

@pytest.mark.parametrize("price,expected_tick", [
    ("1.99", "0.01"),
    ("2.00", "0.02"),   # boundary: 2.00 is NOT below 2
    ("4.99", "0.02"),
    ("5.00", "0.05"),
    ("9.99", "0.05"),
    ("10.00", "0.10"),
    ("24.99", "0.10"),
    ("25.00", "0.25"),  # boundary: 25.00 is NOT below 25
    ("99.99", "0.25"),
    ("100.00", "0.50"),
    ("199.99", "0.50"),
    ("200.00", "1.00"),
    ("399.99", "1.00"),
    ("400.00", "2.00"),
    ("999998.00", "2.00"),
])
def test_tick_size_at_boundaries(price, expected_tick):
    assert tick_size(Decimal(price), _CFG) == Decimal(expected_tick)


# ── round_to_tick: never in the trader's favour ───────────────────────────────

def test_round_to_tick_buy_rounds_down():
    # 34.567 in 0.25-band → floor to 34.50 (worse for buyer)
    result = round_to_tick(Decimal("34.567"), Side.BUY, _CFG)
    assert result == Decimal("34.50")
    assert is_valid_tick(result, _CFG)


def test_round_to_tick_sell_rounds_up():
    # 34.567 in 0.25-band → ceil to 34.75 (worse for seller)
    result = round_to_tick(Decimal("34.567"), Side.SELL, _CFG)
    assert result == Decimal("34.75")
    assert is_valid_tick(result, _CFG)


def test_round_to_tick_already_valid_unchanged():
    result = round_to_tick(Decimal("34.50"), Side.BUY, _CFG)
    assert result == Decimal("34.50")
    result = round_to_tick(Decimal("34.50"), Side.SELL, _CFG)
    assert result == Decimal("34.50")


def test_round_to_tick_buy_is_never_favourable():
    # Any non-tick price: buy result <= original price
    for price_str in ["1.019", "3.033", "7.07", "15.15", "55.55", "150.3", "300.5", "600.9"]:
        p = Decimal(price_str)
        rounded = round_to_tick(p, Side.BUY, _CFG)
        assert rounded <= p, f"BUY rounded {p} -> {rounded} (should be <= original)"


def test_round_to_tick_sell_is_never_favourable():
    for price_str in ["1.019", "3.033", "7.07", "15.15", "55.55", "150.3", "300.5", "600.9"]:
        p = Decimal(price_str)
        rounded = round_to_tick(p, Side.SELL, _CFG)
        assert rounded >= p, f"SELL rounded {p} -> {rounded} (should be >= original)"


# ── is_valid_tick ─────────────────────────────────────────────────────────────

def test_valid_tick_true():
    assert is_valid_tick(Decimal("34.50"), _CFG)
    assert is_valid_tick(Decimal("100.00"), _CFG)
    assert is_valid_tick(Decimal("200.00"), _CFG)


def test_valid_tick_false():
    assert not is_valid_tick(Decimal("34.51"), _CFG)
    assert not is_valid_tick(Decimal("34.55"), _CFG)


# ── lots_affordable ───────────────────────────────────────────────────────────

def test_lots_affordable_312_thb_with_50k():
    # One lot = 100 × 312 = 31,200 THB; two lots = 62,400 > 50,000
    result = lots_affordable(Decimal("50000"), Decimal("312.00"), "X", _CFG)
    assert result == 1


def test_lots_affordable_50_thb_with_50k():
    result = lots_affordable(Decimal("50000"), Decimal("50.00"), "X", _CFG)
    assert result == 10  # 10 × 100 × 50 = 50,000 exactly


def test_lots_affordable_zero_when_price_exceeds_cash():
    result = lots_affordable(Decimal("5000"), Decimal("100.00"), "X", _CFG)
    assert result == 0  # 1 lot = 10,000 > 5,000


def test_lots_affordable_uses_symbol_override():
    cfg_with_override = MarketConfig.model_validate({
        **_CFG.model_dump(),
        "symbol_lot_overrides": {"PREF": 1},
    })
    # 1-share lot; 5000 / 100 = 50 lots
    result = lots_affordable(Decimal("5000"), Decimal("100.00"), "PREF", cfg_with_override)
    assert result == 50


# ── daily_price_band ──────────────────────────────────────────────────────────

def test_daily_price_band_golden():
    lower, upper = daily_price_band(Decimal("34.50"), _CFG)
    # upper_raw = 34.50 * 1.30 = 44.85 -> tick 0.25 -> floor -> 44.75
    # lower_raw = 34.50 * 0.70 = 24.15 -> tick 0.10 -> ceil  -> 24.20
    assert upper == Decimal("44.75")
    assert lower == Decimal("24.20")


def test_daily_price_band_edges_are_valid_ticks():
    lower, upper = daily_price_band(Decimal("34.50"), _CFG)
    assert is_valid_tick(lower, _CFG)
    assert is_valid_tick(upper, _CFG)


def test_daily_price_band_lower_le_upper():
    lower, upper = daily_price_band(Decimal("100.00"), _CFG)
    assert lower < upper


# ── Dynamic band regime awareness ─────────────────────────────────────────────

def test_dynamic_band_not_active_before_effective_date():
    before = date(2022, 12, 31)
    assert not is_dynamic_band_active(before, _CFG)


def test_dynamic_band_active_on_effective_date():
    on_date = date(2023, 1, 1)
    assert is_dynamic_band_active(on_date, _CFG)


def test_dynamic_band_active_after_effective_date():
    after = date(2024, 6, 1)
    assert is_dynamic_band_active(after, _CFG)


# ── is_tradeable ──────────────────────────────────────────────────────────────

def test_tradeable_symbol_returns_true():
    result = is_tradeable("AAA", _D, _ctx())
    assert result.tradeable is True
    assert result.reason is None


def test_halted_symbol_not_tradeable():
    result = is_tradeable("AAA", _D, _ctx(halted=["AAA"]))
    assert result.tradeable is False
    assert result.reason == "HALTED"


def test_not_listed_symbol_not_tradeable():
    result = is_tradeable("ZZZ", _D, _ctx())  # ZZZ not in listed set
    assert result.tradeable is False
    assert result.reason == "NOT_LISTED"


def test_holiday_not_tradeable():
    trading_days = {date(2024, 1, 3)}  # Jan 2 is not a trading day
    result = is_tradeable("AAA", _D, _ctx(trading_days=trading_days))
    assert result.tradeable is False
    assert result.reason == "HOLIDAY"


def test_tradeable_on_trading_day():
    trading_days = {_D}
    result = is_tradeable("AAA", _D, _ctx(trading_days=trading_days))
    assert result.tradeable is True
