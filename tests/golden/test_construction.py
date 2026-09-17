"""F2 golden tests: portfolio construction — sells before buys, lot rounding,
cash buffer, rebalance tolerance, deterministic tie-breaking.

NAV = 200,000 THB so that 10% target = 20,000 THB > min_economic_notional (~2,006).
Tests use 20% targets (40,000 THB) to stay well above the threshold.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from mqf.backtest.portfolio import construct
from mqf.backtest.types import ConstructionResult, TargetWeight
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
    "max_position_weight": "0.30",    # relaxed for construction tests
    "max_positions": 15,
    "liquidity_cap_pct_adv": "0.05",  # relaxed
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

_SIZING_CFG = SizingConfig.model_validate({
    "cash_buffer_pct": "0.02",
    "rebalance_tolerance": "0.20",
    "settlement_days": 2,
    "settlement_available_immediately": True,
})

_ENGINE = RiskEngine(_RISK_CFG, _COST_CFG, _MARKET_CFG)

# NAV chosen so 20% target > min_economic_notional (~2,006 THB)
_NAV = Decimal("200000")
_PRICE = Decimal("50.00")
# 20% * 200 000 = 40 000 THB; one lot = 5 000 THB → 8 lots = 800 shares
_TARGET_QTY = 800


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
    adv: dict[str, str] | None = None,
    sector: dict[str, str] | None = None,
) -> MarketContext:
    pc = {s: Decimal(prices[s]) if prices else _PRICE for s in symbols}
    adv_map = {s: Decimal(adv[s]) if adv else Decimal("100000000") for s in symbols}
    return MarketContext(
        trade_date=_D,
        prev_close=pc,
        bars={},
        halted=frozenset(),
        adv_20=adv_map,
        sector=sector or {},
        listed=frozenset(symbols),
    )


def _tw(symbol: str, weight: str, score: str = "1.0") -> TargetWeight:
    return TargetWeight(symbol=symbol, weight=Decimal(weight), score=Decimal(score))


# ── Basic buy order generation ────────────────────────────────────────────────

def test_construct_generates_buy_for_new_position():
    # 20% of 200 000 = 40 000 THB → 800 shares at 50.00; well above min notional
    targets = [_tw("AAA", "0.20")]
    state = _state()
    ctx = _ctx(["AAA"])
    result = construct(targets, state, ctx, _ENGINE, _SIZING_CFG, _MARKET_CFG)
    buy_orders = [o for o in result.orders if o.symbol == "AAA" and o.side == Side.BUY]
    assert len(buy_orders) == 1
    assert buy_orders[0].target_qty > 0


def test_construct_buy_qty_is_whole_lots():
    targets = [_tw("AAA", "0.20")]
    state = _state()
    ctx = _ctx(["AAA"])
    result = construct(targets, state, ctx, _ENGINE, _SIZING_CFG, _MARKET_CFG)
    for o in result.orders:
        assert o.target_qty % 100 == 0, f"Order qty {o.target_qty} not a multiple of 100"


def test_construct_buy_qty_respects_target_weight():
    # NAV=200 000, target=20%, price=50.00 → 800 shares
    targets = [_tw("AAA", "0.20")]
    state = _state()
    ctx = _ctx(["AAA"])
    result = construct(targets, state, ctx, _ENGINE, _SIZING_CFG, _MARKET_CFG)
    buy_orders = [o for o in result.orders if o.symbol == "AAA" and o.side == Side.BUY]
    assert buy_orders[0].target_qty == _TARGET_QTY


# ── Sell before buy ───────────────────────────────────────────────────────────

def test_construct_sells_exit_before_buys():
    # Hold BBB (500 shares at 50 = 25 000 > min notional; not in new targets), buy AAA
    positions = {"BBB": Position("BBB", 500, _PRICE, _D)}
    state = _state(positions=positions, cash=_NAV)
    targets = [_tw("AAA", "0.20")]
    ctx = _ctx(["AAA", "BBB"])
    result = construct(targets, state, ctx, _ENGINE, _SIZING_CFG, _MARKET_CFG)

    sell_idxs = [i for i, o in enumerate(result.orders) if o.side == Side.SELL]
    buy_idxs = [i for i, o in enumerate(result.orders) if o.side == Side.BUY]
    if sell_idxs and buy_idxs:
        assert max(sell_idxs) < min(buy_idxs), "Buys appear before sells"


def test_construct_exit_position_not_in_targets():
    # 600 shares at 50 = 30 000 > min notional
    positions = {"BBB": Position("BBB", 600, _PRICE, _D)}
    state = _state(positions=positions, cash=_NAV)
    targets = [_tw("AAA", "0.20")]
    ctx = _ctx(["AAA", "BBB"])
    result = construct(targets, state, ctx, _ENGINE, _SIZING_CFG, _MARKET_CFG)
    sell_symbols = {o.symbol for o in result.orders if o.side == Side.SELL}
    assert "BBB" in sell_symbols


# ── Rebalance tolerance: small drift is skipped ───────────────────────────────

def test_rebalance_tolerance_skips_small_drift():
    # Hold 800 AAA @ 50.00 = 40 000 = 20% of 200 000
    # Target 21% — drift = |20%-21%| / 21% = 4.76% < 20% tolerance → no rebalance
    positions = {"AAA": Position("AAA", _TARGET_QTY, _PRICE, _D)}
    state = _state(positions=positions, cash=Decimal("160000"))
    targets = [_tw("AAA", "0.21")]   # slight drift within tolerance
    ctx = _ctx(["AAA"])
    result = construct(targets, state, ctx, _ENGINE, _SIZING_CFG, _MARKET_CFG)
    aaa_orders = [o for o in result.orders if o.symbol == "AAA"]
    assert aaa_orders == [], f"Expected no orders but got {aaa_orders}"


def test_rebalance_tolerance_triggers_on_large_drift():
    # NAV=300 000; hold 800 AAA = 40 000 = 13% weight; target 40% → 200% drift >> 20%
    # After RSK_POS_WEIGHT resize: max_additional = 30%*300k - 40k = 50k
    # → 1000 shares = 50k > min_economic_notional (~2,006 THB) ✓
    big_nav = Decimal("300000")
    positions = {"AAA": Position("AAA", _TARGET_QTY, _PRICE, _D)}
    state = _state(nav=big_nav, positions=positions, cash=Decimal("260000"))
    targets = [_tw("AAA", "0.40")]
    ctx = _ctx(["AAA"])
    result = construct(targets, state, ctx, _ENGINE, _SIZING_CFG, _MARKET_CFG)
    buy_orders = [o for o in result.orders if o.symbol == "AAA" and o.side == Side.BUY]
    assert len(buy_orders) > 0


# ── Cash buffer: construction does not spend below buffer ─────────────────────

def test_construct_leaves_nonnegative_projected_cash():
    targets = [_tw("AAA", "0.20"), _tw("BBB", "0.20")]
    state = _state()
    ctx = _ctx(["AAA", "BBB"])
    result = construct(targets, state, ctx, _ENGINE, _SIZING_CFG, _MARKET_CFG)
    assert result.projected_cash >= Decimal("0")


# ── Deterministic tie-breaking ────────────────────────────────────────────────

def test_construct_deterministic_same_score():
    # Two symbols at equal score and price; order must be the same across calls
    targets = [_tw("BBB", "0.20", score="1.0"), _tw("AAA", "0.20", score="1.0")]
    state = _state()
    ctx = _ctx(["AAA", "BBB"])

    result1 = construct(targets, state, ctx, _ENGINE, _SIZING_CFG, _MARKET_CFG)
    result2 = construct(targets, state, ctx, _ENGINE, _SIZING_CFG, _MARKET_CFG)

    symbols1 = [(o.symbol, o.side) for o in result1.orders]
    symbols2 = [(o.symbol, o.side) for o in result2.orders]
    assert symbols1 == symbols2


# ── No cash → no buys ─────────────────────────────────────────────────────────

def test_no_cash_produces_no_buy_orders():
    targets = [_tw("AAA", "0.20")]
    state = _state(nav=_NAV, cash=Decimal("0"))
    ctx = _ctx(["AAA"])
    result = construct(targets, state, ctx, _ENGINE, _SIZING_CFG, _MARKET_CFG)
    buy_orders = [o for o in result.orders if o.side == Side.BUY]
    assert buy_orders == []


# ── ConstructionResult has projected weights ──────────────────────────────────

def test_construction_result_has_projected_weights():
    targets = [_tw("AAA", "0.20")]
    state = _state()
    ctx = _ctx(["AAA"])
    result = construct(targets, state, ctx, _ENGINE, _SIZING_CFG, _MARKET_CFG)
    assert isinstance(result, ConstructionResult)
    if any(o.symbol == "AAA" for o in result.orders):
        assert "AAA" in result.projected_weights


# ── Multiple targets: sells first, then buys by descending score ───────────────

def test_multiple_targets_sell_then_buy_ordering():
    # Hold CCC (600 shares = 30 000 > min notional) as exit; buy AAA and BBB
    positions = {"CCC": Position("CCC", 600, _PRICE, _D)}
    state = _state(positions=positions, cash=_NAV)
    targets = [
        _tw("AAA", "0.20", score="2.0"),
        _tw("BBB", "0.20", score="1.0"),
    ]
    ctx = _ctx(["AAA", "BBB", "CCC"])
    result = construct(targets, state, ctx, _ENGINE, _SIZING_CFG, _MARKET_CFG)

    sell_idxs = [i for i, o in enumerate(result.orders) if o.side == Side.SELL]
    buy_idxs = [i for i, o in enumerate(result.orders) if o.side == Side.BUY]
    if sell_idxs and buy_idxs:
        assert max(sell_idxs) < min(buy_idxs)


def test_higher_score_buys_first():
    # AAA score=3, BBB score=1 — AAA should appear before BBB in buy list
    targets = [
        _tw("BBB", "0.20", score="1.0"),
        _tw("AAA", "0.20", score="3.0"),
    ]
    state = _state()
    ctx = _ctx(["AAA", "BBB"])
    result = construct(targets, state, ctx, _ENGINE, _SIZING_CFG, _MARKET_CFG)
    buy_orders = [o for o in result.orders if o.side == Side.BUY]
    buy_symbols = [o.symbol for o in buy_orders]
    if "AAA" in buy_symbols and "BBB" in buy_symbols:
        assert buy_symbols.index("AAA") < buy_symbols.index("BBB")
