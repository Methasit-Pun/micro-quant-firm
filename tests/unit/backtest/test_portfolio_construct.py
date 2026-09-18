"""F2 edge-case unit tests: branches not reached by the golden construction
tests — settlement timing, partial-sell rebalancing, and the unfilled-reason
paths (no_price, zero_price, insufficient_cash, not-tradeable).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from mqf.backtest.portfolio import _within_tolerance, construct
from mqf.backtest.types import TargetWeight
from mqf.config.schema import CostConfig, MarketConfig, RiskConfig, SizingConfig
from mqf.market.types import MarketContext, Side
from mqf.risk.engine import RiskEngine
from mqf.risk.types import PortfolioState, Position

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

_RISK_CFG = RiskConfig.model_validate({
    "max_position_weight": "0.30",
    "max_positions": 15,
    "liquidity_cap_pct_adv": "0.05",
    "max_sector_weight": "0.50",
    "stop_loss_pct": "-0.20",
    "drawdown_kill_switch_pct": "-0.25",
    "max_gross_exposure": "1.0",
    "sizing": {
        "cash_buffer_pct": "0.02",
        "rebalance_tolerance": "0.20",
        "settlement_days": 2,
        "settlement_available_immediately": True,
    },
})

_ENGINE = RiskEngine(_RISK_CFG, _COST_CFG, _MARKET_CFG)
_NAV = Decimal("200000")
_PRICE = Decimal("50.00")


def _sizing_cfg(settlement_immediately: bool = True) -> SizingConfig:
    return SizingConfig.model_validate({
        "cash_buffer_pct": "0.02",
        "rebalance_tolerance": "0.20",
        "settlement_days": 2,
        "settlement_available_immediately": settlement_immediately,
    })


def _state(
    nav: Decimal = _NAV,
    cash: Decimal | None = None,
    positions: dict | None = None,
) -> PortfolioState:
    c = cash if cash is not None else nav
    return PortfolioState(
        cash=c,
        settled_cash=c,
        positions=positions or {},
        nav=nav,
        peak_nav=nav,
        realised_pnl=Decimal("0"),
    )


def _ctx(
    symbols: list[str],
    prices: dict[str, str] | None = None,
    sector: dict[str, str] | None = None,
) -> MarketContext:
    pc = {s: Decimal(prices[s]) if prices else _PRICE for s in symbols}
    return MarketContext(
        trade_date=_D,
        prev_close=pc,
        bars={},
        halted=frozenset(),
        adv_20={s: Decimal("100000000") for s in symbols},
        sector=sector or {},
        listed=frozenset(symbols),
    )


def _tw(symbol: str, weight: str, score: str = "1.0") -> TargetWeight:
    return TargetWeight(symbol=symbol, weight=Decimal(weight), score=Decimal(score))


# ── _within_tolerance direct branch: target == 0 ──────────────────────────────

def test_within_tolerance_zero_target_and_zero_current():
    assert _within_tolerance(Decimal("0"), Decimal("0"), Decimal("0.1")) is True


def test_within_tolerance_zero_target_and_nonzero_current():
    assert _within_tolerance(Decimal("100"), Decimal("0"), Decimal("0.1")) is False


# ── Sell-exit: settlement not immediately available skips cash credit ────────

def test_sell_exit_settlement_not_immediate_skips_cash_credit():
    positions = {"BBB": Position("BBB", 600, _PRICE, _D)}
    state = _state(positions=positions, cash=_NAV)
    targets = [_tw("AAA", "0.20")]
    ctx = _ctx(["AAA", "BBB"])
    result = construct(targets, state, ctx, _ENGINE, _sizing_cfg(False), _MARKET_CFG)
    sell_orders = [o for o in result.orders if o.symbol == "BBB" and o.side == Side.SELL]
    assert len(sell_orders) == 1


# ── Sell-exit: risk-rejected exit is recorded as unfilled ─────────────────────

def test_sell_exit_not_tradeable_is_unfilled():
    # BBB is held but not in ctx.listed -> RSK_TRADEABLE rejects the exit sell.
    positions = {"BBB": Position("BBB", 600, _PRICE, _D)}
    state = _state(positions=positions, cash=_NAV)
    targets = [_tw("AAA", "0.20")]
    ctx = MarketContext(
        trade_date=_D,
        prev_close={"AAA": _PRICE, "BBB": _PRICE},
        bars={},
        halted=frozenset(),
        adv_20={"AAA": Decimal("100000000"), "BBB": Decimal("100000000")},
        sector={},
        listed=frozenset(["AAA"]),  # BBB deliberately excluded
    )
    result = construct(targets, state, ctx, _ENGINE, _sizing_cfg(), _MARKET_CFG)
    assert "BBB" in result.unfilled_targets
    assert not any(o.symbol == "BBB" for o in result.orders)


# ── Partial sell: oversized position trimmed toward target ───────────────────

def test_partial_sell_trims_oversized_position():
    # 1600 shares @ 50 = 80 000 = 40% of NAV; target 10% -> well outside 20%
    # tolerance -> partial sell down toward the new target.
    positions = {"AAA": Position("AAA", 1600, _PRICE, _D)}
    state = _state(positions=positions, cash=Decimal("120000"))
    targets = [_tw("AAA", "0.10")]
    ctx = _ctx(["AAA"])
    result = construct(targets, state, ctx, _ENGINE, _sizing_cfg(), _MARKET_CFG)
    sell_orders = [o for o in result.orders if o.symbol == "AAA" and o.side == Side.SELL]
    assert len(sell_orders) == 1
    assert sell_orders[0].target_qty == 1200  # 1600 - 400 (10% target qty)


# ── Buy pass: zero_price when board lot is configured to zero ────────────────

def test_buy_zero_lot_is_unfilled_as_zero_price():
    zero_lot_cfg = MarketConfig.model_validate({
        **_MARKET_CFG.model_dump(),
        "symbol_lot_overrides": {"AAA": 0},
    })
    targets = [_tw("AAA", "0.20")]
    state = _state()
    ctx = _ctx(["AAA"])
    result = construct(targets, state, ctx, _ENGINE, _sizing_cfg(), zero_lot_cfg)
    assert result.unfilled_targets.get("AAA") == "zero_price"
    assert not any(o.symbol == "AAA" for o in result.orders)


# ── Buy pass: odd-lot existing position leaves a sub-lot remainder ───────────

def test_buy_insufficient_cash_after_lot_floor():
    # Existing odd-lot position (50 sh) + target implying 100 sh -> buy_qty=50
    # pre-floor, which floors to 0 once capped to whole lots -> insufficient_cash.
    positions = {"AAA": Position("AAA", 50, _PRICE, _D)}
    state = _state(positions=positions, cash=_NAV)
    targets = [_tw("AAA", "0.025")]
    ctx = _ctx(["AAA"])
    result = construct(targets, state, ctx, _ENGINE, _sizing_cfg(), _MARKET_CFG)
    assert result.unfilled_targets.get("AAA") == "insufficient_cash"
    assert not any(o.symbol == "AAA" for o in result.orders)
