"""E4 golden tests: fill simulation, slippage, participation cap, halt handling.

All expected values are hand-computed. The adversity invariant holds throughout:
BUY fills at >= open; SELL fills at <= open.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from mqf.backtest.execution import simulate_fill_with_market
from mqf.backtest.types import Fill
from mqf.config.schema import CostConfig, ExecutionConfig, MarketConfig
from mqf.market.types import MarketContext, PriceBar, Side
from mqf.risk.types import ApprovedOrder

_D = date(2024, 1, 2)

_COST_CFG = CostConfig.model_validate({
    "commission_rate": "0.00157",
    "commission_min_thb": "50",
    "min_commission_basis": "per_trade",
    "trading_fee_rate": "0.00005",
    "clearing_fee_rate": "0.00001",
    "regulatory_fee_rate": "0.00001",
    "vat_rate": "0.07",
    "vat_applies_to": ["commission"],
    "source_note": "test",
    "verified_on": "2026-01-01",
})

_MARKET_CFG = MarketConfig.model_validate({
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
    "source_note": "test",
    "verified_on": "2026-01-01",
})

_EXEC_NO_SLIPPAGE = ExecutionConfig.model_validate({
    "slippage_model": "zero",
    "impact_k": "0.0",
    "max_participation_pct": "0.10",
    "unfilled_policy": "carry",
    "carry_days": 2,
})

_EXEC_WITH_SLIPPAGE = ExecutionConfig.model_validate({
    "slippage_model": "spread_plus_impact",
    "impact_k": "0.1",
    "max_participation_pct": "0.10",
    "unfilled_policy": "carry",
    "carry_days": 2,
})


def _bar(
    symbol: str = "AAA",
    open_: str = "50.00",
    close: str = "50.00",
    volume: int = 1_000_000,
    value_thb: str = "50000000",
    is_halted: bool = False,
) -> PriceBar:
    o = Decimal(open_)
    return PriceBar(
        symbol=symbol, date=_D,
        open=o, high=o * Decimal("1.02"),
        low=o * Decimal("0.98"), close=Decimal(close),
        volume=volume, value_thb=Decimal(value_thb),
        is_halted=is_halted,
    )


def _ctx(
    prev_close: str | None = "50.00",
    adv: str = "10000000",
    halted: tuple = (),
    listed: tuple = ("AAA",),
) -> MarketContext:
    return MarketContext(
        trade_date=_D,
        prev_close={"AAA": Decimal(prev_close)} if prev_close else {},
        bars={},
        halted=frozenset(halted),
        adv_20={"AAA": Decimal(adv)},
        sector={},
        listed=frozenset(listed),
    )


def _order(qty: int = 100, side: Side = Side.BUY, price: str = "50.00") -> ApprovedOrder:
    return ApprovedOrder(
        symbol="AAA", side=side, approved_qty=qty,
        ref_price=Decimal(price), trade_date=_D,
        binding_rules=(), notes=(),
    )


# ── Halted symbol produces zero fill ─────────────────────────────────────────

def test_halted_bar_fills_zero():
    fill = simulate_fill_with_market(
        _order(), _bar(is_halted=True), _ctx(), _EXEC_NO_SLIPPAGE, _COST_CFG, _MARKET_CFG
    )
    assert fill.qty == 0
    assert fill.reason == "HALTED"


def test_halted_context_fills_zero():
    fill = simulate_fill_with_market(
        _order(), _bar(), _ctx(halted=("AAA",)), _EXEC_NO_SLIPPAGE, _COST_CFG, _MARKET_CFG
    )
    assert fill.qty == 0
    assert fill.reason == "HALTED"


# ── Zero-volume bar fills zero ────────────────────────────────────────────────

def test_zero_volume_fills_zero():
    fill = simulate_fill_with_market(
        _order(), _bar(volume=0, value_thb="0"),
        _ctx(), _EXEC_NO_SLIPPAGE, _COST_CFG, _MARKET_CFG
    )
    assert fill.qty == 0
    assert fill.reason == "NO_VOLUME"


# ── No-slippage fill at open ──────────────────────────────────────────────────

def test_no_slippage_buy_fills_at_open():
    fill = simulate_fill_with_market(
        _order(100, Side.BUY), _bar(open_="50.00"),
        _ctx(), _EXEC_NO_SLIPPAGE, _COST_CFG, _MARKET_CFG,
    )
    assert fill.qty == 100
    assert fill.price == Decimal("50.00")


def test_no_slippage_sell_fills_at_open():
    fill = simulate_fill_with_market(
        _order(100, Side.SELL), _bar(open_="50.00"),
        _ctx(), _EXEC_NO_SLIPPAGE, _COST_CFG, _MARKET_CFG,
    )
    assert fill.qty == 100
    assert fill.price == Decimal("50.00")


# ── Slippage adversity: buy pays more, sell receives less ─────────────────────

def test_slippage_buy_price_above_open():
    fill = simulate_fill_with_market(
        _order(100, Side.BUY), _bar(open_="50.00"),
        _ctx(), _EXEC_WITH_SLIPPAGE, _COST_CFG, _MARKET_CFG,
    )
    assert fill.qty == 100
    assert fill.price >= Decimal("50.00"), f"BUY fill price {fill.price} < open 50.00"


def test_slippage_sell_price_below_open():
    fill = simulate_fill_with_market(
        _order(100, Side.SELL), _bar(open_="50.00"),
        _ctx(), _EXEC_WITH_SLIPPAGE, _COST_CFG, _MARKET_CFG,
    )
    assert fill.qty == 100
    assert fill.price <= Decimal("50.00"), f"SELL fill price {fill.price} > open 50.00"


def test_slippage_buy_price_is_valid_tick():
    from mqf.market.rules import is_valid_tick
    fill = simulate_fill_with_market(
        _order(100, Side.BUY), _bar(open_="50.00"),
        _ctx(), _EXEC_WITH_SLIPPAGE, _COST_CFG, _MARKET_CFG,
    )
    assert is_valid_tick(fill.price, _MARKET_CFG), f"Fill price {fill.price} not on tick"


# ── Participation cap ─────────────────────────────────────────────────────────

def test_participation_cap_limits_fill_qty():
    # value_thb = 1_000_000; 10% cap = 100_000 THB; at 50.00/sh → max 2000 shares
    # Order for 5000 shares → capped at 2000
    fill = simulate_fill_with_market(
        _order(5000, Side.BUY), _bar(value_thb="1000000", volume=20000),
        _ctx(), _EXEC_WITH_SLIPPAGE, _COST_CFG, _MARKET_CFG,
    )
    assert fill.qty <= 2000
    assert fill.unfilled_qty > 0


def test_participation_cap_zero_volume_gives_zero_fill():
    # Tiny value: 10% cap = 1 THB; at 50/sh → 0 shares
    fill = simulate_fill_with_market(
        _order(100, Side.BUY), _bar(value_thb="10", volume=1),
        _ctx(), _EXEC_WITH_SLIPPAGE, _COST_CFG, _MARKET_CFG,
    )
    assert fill.qty == 0
    assert fill.reason == "PARTICIPATION_CAP"


# ── Price band constrains fill price ─────────────────────────────────────────

def test_buy_fill_capped_at_upper_band():
    # prev_close = 50.00; upper band = 50 × 1.30 = 65.00; tick-rounded = 65.00
    # Set open price above band to verify capping
    fill = simulate_fill_with_market(
        _order(100, Side.BUY), _bar(open_="70.00"),
        _ctx(prev_close="50.00"), _EXEC_NO_SLIPPAGE, _COST_CFG, _MARKET_CFG,
    )
    # fill_price must be <= 65.00 (upper band)
    from mqf.market.rules import daily_price_band
    _, upper = daily_price_band(Decimal("50.00"), _MARKET_CFG)
    assert fill.price <= upper or fill.qty == 0


def test_sell_fill_floored_at_lower_band():
    # prev_close = 50.00; lower band = 50 × 0.70 = 35.00; tick-rounded ceil = 35.00
    # Set open below band
    fill = simulate_fill_with_market(
        _order(100, Side.SELL), _bar(open_="25.00"),
        _ctx(prev_close="50.00"), _EXEC_NO_SLIPPAGE, _COST_CFG, _MARKET_CFG,
    )
    from mqf.market.rules import daily_price_band
    lower, _ = daily_price_band(Decimal("50.00"), _MARKET_CFG)
    assert fill.price >= lower or fill.qty == 0


# ── Fill carries a correct CostBreakdown ─────────────────────────────────────

def test_fill_costs_gross_equals_qty_times_price():
    fill = simulate_fill_with_market(
        _order(100, Side.BUY), _bar(open_="50.00"),
        _ctx(), _EXEC_NO_SLIPPAGE, _COST_CFG, _MARKET_CFG,
    )
    assert fill.costs.gross == Decimal(fill.qty) * fill.price


def test_fill_costs_net_cash_flow_negative_on_buy():
    fill = simulate_fill_with_market(
        _order(100, Side.BUY), _bar(open_="50.00"),
        _ctx(), _EXEC_NO_SLIPPAGE, _COST_CFG, _MARKET_CFG,
    )
    if fill.qty > 0:
        assert fill.costs.net_cash_flow < Decimal("0")


def test_fill_costs_net_cash_flow_positive_on_sell():
    fill = simulate_fill_with_market(
        _order(100, Side.SELL), _bar(open_="50.00"),
        _ctx(), _EXEC_NO_SLIPPAGE, _COST_CFG, _MARKET_CFG,
    )
    if fill.qty > 0:
        assert fill.costs.net_cash_flow > Decimal("0")


# ── Partial fill records unfilled_qty correctly ───────────────────────────────

def test_partial_fill_unfilled_qty():
    # 10% cap of 1M = 100k THB, at 50 → 2000 shares; order 5000
    fill = simulate_fill_with_market(
        _order(5000, Side.BUY), _bar(value_thb="1000000", volume=20000),
        _ctx(), _EXEC_WITH_SLIPPAGE, _COST_CFG, _MARKET_CFG,
    )
    assert fill.qty + fill.unfilled_qty == 5000
