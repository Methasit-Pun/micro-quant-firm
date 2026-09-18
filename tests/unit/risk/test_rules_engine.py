"""F1 unit tests: one test per rule at/below/above threshold.

Every rule is exercised in isolation with a synthetic PortfolioState.
No full backtest required.
"""

from __future__ import annotations

import inspect
from datetime import date
from decimal import Decimal

import pytest

from mqf.config.schema import CostConfig, MarketConfig, RiskConfig
from mqf.market.types import MarketContext, Side
from mqf.risk.engine import DrawdownKillSwitch, RiskEngine, RiskError
from mqf.risk.types import PortfolioState, Position, ProposedOrder

_D = date(2024, 6, 1)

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
    "max_position_weight": "0.15",
    "max_positions": 15,
    "liquidity_cap_pct_adv": "0.01",
    "max_sector_weight": "0.35",
    "stop_loss_pct": "-0.20",
    "drawdown_kill_switch_pct": "-0.25",
    "max_gross_exposure": "1.0",
    "sizing": {
        "cash_buffer_pct": "0.02",
        "rebalance_tolerance": "0.20",
        "settlement_days": 2,
        "settlement_available_immediately": False,
    },
})

_ENGINE = RiskEngine(_RISK_CFG, _COST_CFG, _MARKET_CFG)


def _state(
    nav: Decimal = Decimal("50000"),
    cash: Decimal | None = None,
    positions: dict | None = None,
    peak_nav: Decimal | None = None,
) -> PortfolioState:
    return PortfolioState(
        cash=cash if cash is not None else nav,
        settled_cash=cash if cash is not None else nav,
        positions=positions or {},
        nav=nav,
        peak_nav=peak_nav if peak_nav is not None else nav,
        realised_pnl=Decimal("0"),
    )


def _ctx(
    listed=("AAA",),
    halted=(),
    adv: dict | None = None,
    sector: dict | None = None,
) -> MarketContext:
    return MarketContext(
        trade_date=_D,
        prev_close={sym: Decimal("34.50") for sym in listed},
        bars={},
        halted=frozenset(halted),
        adv_20=adv or {sym: Decimal("10000000") for sym in listed},
        sector=sector or {},
        listed=frozenset(listed),
    )


def _order(
    qty: int = 100, price: str = "34.50", side: Side = Side.BUY, symbol: str = "AAA"
) -> ProposedOrder:
    return ProposedOrder(
        symbol=symbol,
        side=side,
        target_qty=qty,
        ref_price=Decimal(price),
        trade_date=_D,
    )


# ── RSK_NO_SHORT: reject short selling outright ───────────────────────────────

def test_no_short_raises_on_sell_without_position():
    with pytest.raises(RiskError, match="RSK_NO_SHORT"):
        _ENGINE.apply(_order(100, side=Side.SELL), _state(), _ctx())


def test_sell_with_position_is_allowed():
    positions = {"AAA": Position("AAA", 100, Decimal("34.50"), _D)}
    state = _state(positions=positions)
    decision = _ENGINE.apply(_order(100, side=Side.SELL), state, _ctx())
    assert decision.approved_qty > 0


# ── RSK_TRADEABLE ─────────────────────────────────────────────────────────────

def test_tradeable_rule_rejects_halted():
    decision = _ENGINE.apply(_order(), _state(), _ctx(halted=("AAA",)))
    assert decision.approved_qty == 0
    assert "RSK_TRADEABLE" in decision.binding_rules


def test_tradeable_rule_rejects_not_listed():
    decision = _ENGINE.apply(_order(symbol="ZZZ"), _state(), _ctx(listed=("AAA",)))
    assert decision.approved_qty == 0
    assert "RSK_TRADEABLE" in decision.binding_rules


# ── RSK_POS_WEIGHT: resize to lot below cap ───────────────────────────────────

def test_pos_weight_resizes_large_order():
    # NAV = 50000, cap = 15% = 7500 THB
    # Order for 1000 shares at 34.50 = 34500 THB (69% of NAV) → must resize
    nav = Decimal("50000")
    decision = _ENGINE.apply(_order(1000), _state(nav=nav), _ctx())
    # max_qty = 7500 / 34.50 = 217 → lot-align → 200
    assert decision.approved_qty == 200
    assert "RSK_POS_WEIGHT" in decision.binding_rules


def test_pos_weight_order_within_cap_not_resized():
    # 100 shares at 34.50 = 3450 < 7500 (15% of 50k)
    decision = _ENGINE.apply(_order(100), _state(), _ctx())
    assert "RSK_POS_WEIGHT" not in decision.binding_rules


# ── RSK_MAX_POSITIONS ─────────────────────────────────────────────────────────

def test_max_positions_blocks_new_entry_at_cap():
    positions = {
        f"SYM{i:02d}": Position(f"SYM{i:02d}", 100, Decimal("34.50"), _D)
        for i in range(15)
    }
    state = _state(positions=positions)
    listed = list(positions.keys()) + ["AAA"]
    decision = _ENGINE.apply(_order(), state, _ctx(listed=listed))
    assert decision.approved_qty == 0
    assert "RSK_MAX_POSITIONS" in decision.binding_rules


def test_max_positions_allows_existing_position_buy():
    positions = {
        f"SYM{i:02d}": Position(f"SYM{i:02d}", 100, Decimal("34.50"), _D)
        for i in range(14)
    }
    # AAA is not yet in positions, and 14 < 15 → allowed
    state = _state(positions=positions, cash=Decimal("50000"))
    listed = list(positions.keys()) + ["AAA"]
    decision = _ENGINE.apply(_order(), state, _ctx(listed=listed))
    assert "RSK_MAX_POSITIONS" not in decision.binding_rules


# ── RSK_LIQUIDITY ─────────────────────────────────────────────────────────────

def test_liquidity_cap_resizes_order():
    # adv_20 = 100,000 THB, cap = 1% → max_value = 1000 THB
    # 1000 / 34.50 = 28.98 → 28 shares → lot-align → 0
    adv = {"AAA": Decimal("100000")}
    decision = _ENGINE.apply(_order(1000), _state(), _ctx(adv=adv))
    assert "RSK_LIQUIDITY" in decision.binding_rules


# ── RSK_CASH ──────────────────────────────────────────────────────────────────

def test_cash_rule_resizes_when_insufficient():
    # Only 1000 THB cash, order for 100 shares at 34.50 = 3450 THB
    state = _state(nav=Decimal("50000"), cash=Decimal("1000"))
    decision = _ENGINE.apply(_order(100), state, _ctx())
    # 1000 / 34.50 = 28.98 → 28 → lot-align → 0 (below one lot)
    assert "RSK_CASH" in decision.binding_rules


# ── RSK_MIN_NOTIONAL ──────────────────────────────────────────────────────────

def test_min_notional_rejects_tiny_order():
    # 1 share at 1.00 THB = 1 THB notional — well below economic minimum
    state = _state(nav=Decimal("50000"))
    decision = _ENGINE.apply(
        ProposedOrder("AAA", Side.BUY, 1, Decimal("1.00"), _D),
        state,
        _ctx(adv={"AAA": Decimal("100000000")}),
    )
    assert decision.approved_qty == 0
    assert "RSK_MIN_NOTIONAL" in decision.binding_rules


# ── RSK_DRAWDOWN kill-switch ──────────────────────────────────────────────────

def test_drawdown_kill_switch_fires():
    # peak_nav = 50000, nav = 37000 → drawdown = 26% > 25% threshold
    state = _state(
        nav=Decimal("37000"),
        cash=Decimal("37000"),
        peak_nav=Decimal("50000"),
        positions={"AAA": Position("AAA", 100, Decimal("30"), _D)},
    )
    with pytest.raises(DrawdownKillSwitch) as exc_info:
        _ENGINE.apply(_order(100, symbol="BBB"), state, _ctx(listed=("AAA", "BBB")))
    assert "AAA" in exc_info.value.flatten_symbols


def test_drawdown_kill_switch_not_fired_below_threshold():
    # drawdown = 10%, below 25% threshold
    state = _state(nav=Decimal("45000"), peak_nav=Decimal("50000"))
    decision = _ENGINE.apply(_order(100), state, _ctx())
    # Should not raise, order proceeds normally
    assert decision is not None


# ── Resize then check min_notional interaction ────────────────────────────────

def test_resize_then_min_notional_check():
    # An order resized by cap to a tiny notional is then rejected by min_notional
    # cap = 15% of 50000 = 7500, but adv cap: adv_20 = 1000, 1% = 10 THB
    # At 34.50/share: 10/34.50 = 0 shares → lot-align → 0 → min_notional check
    adv = {"AAA": Decimal("1000")}  # very thin — 1% = 10 THB max
    state = _state(nav=Decimal("50000"))
    decision = _ENGINE.apply(_order(1000), state, _ctx(adv=adv))
    assert decision.approved_qty == 0
    # Either RSK_LIQUIDITY or RSK_MIN_NOTIONAL should appear
    assert len(decision.binding_rules) > 0


# ── No override path ──────────────────────────────────────────────────────────

def test_no_override_parameter_on_apply():
    sig = inspect.signature(RiskEngine.apply)
    for name in sig.parameters:
        assert name not in ("force", "ignore_rules", "override", "bypass"), (
            f"RiskEngine.apply has forbidden override parameter: {name!r}"
        )


def test_no_override_parameter_on_check_portfolio():
    sig = inspect.signature(RiskEngine.check_portfolio)
    for name in sig.parameters:
        assert name not in ("force", "ignore_rules", "override", "bypass")


# ── check_portfolio detects drift breaches ────────────────────────────────────

def test_check_portfolio_detects_position_weight_breach():
    # One position worth 50% of NAV (well above 15% cap)
    positions = {"AAA": Position("AAA", 1000, Decimal("50.00"), _D)}
    state = _state(nav=Decimal("50000"), positions=positions)
    ctx = MarketContext(
        trade_date=_D,
        prev_close={"AAA": Decimal("25.00")},  # 1000 × 25 = 25,000 = 50% of 50k
        bars={},
        halted=frozenset(),
        adv_20={},
        sector={},
        listed=frozenset(["AAA"]),
    )
    breaches = _ENGINE.check_portfolio(state, ctx)
    rule_ids = [b.rule_id for b in breaches]
    assert "RSK_POS_WEIGHT" in rule_ids


def test_check_portfolio_detects_stop_loss():
    # Position down 25% (stop at -20%)
    positions = {"AAA": Position("AAA", 100, Decimal("50.00"), _D)}
    state = _state(nav=Decimal("50000"), positions=positions)
    ctx = MarketContext(
        trade_date=_D,
        prev_close={"AAA": Decimal("37.00")},  # -26% from 50
        bars={},
        halted=frozenset(),
        adv_20={},
        sector={},
        listed=frozenset(["AAA"]),
    )
    breaches = _ENGINE.check_portfolio(state, ctx)
    assert any(b.rule_id == "RSK_STOP_LOSS" for b in breaches)


# ── Drawdown check skipped when there is no peak yet ──────────────────────────

def test_drawdown_check_skipped_when_peak_nav_zero():
    # peak_nav <= 0 means the "state.peak_nav > 0" guard short-circuits: no
    # drawdown ratio is computed and no kill-switch can fire.
    state = _state(nav=Decimal("50000"), peak_nav=Decimal("0"))
    decision = _ENGINE.apply(_order(100), state, _ctx())
    assert decision is not None


# ── RSK_POS_WEIGHT: hard reject when already at the cap ───────────────────────

def test_pos_weight_hard_rejects_when_already_at_cap():
    # NAV=50000, cap=15% => 7500 THB. Existing position already worth 10350.
    positions = {"AAA": Position("AAA", 300, Decimal("34.50"), _D)}
    state = _state(nav=Decimal("50000"), positions=positions)
    decision = _ENGINE.apply(_order(100), state, _ctx())
    assert decision.approved_qty == 0
    assert "RSK_POS_WEIGHT" in decision.binding_rules


# ── RSK_LIQUIDITY: skipped entirely when ADV is unknown/zero ──────────────────

def test_liquidity_rule_skipped_when_adv_is_zero():
    decision = _ENGINE.apply(_order(100), _state(), _ctx(adv={"AAA": Decimal("0")}))
    assert "RSK_LIQUIDITY" not in decision.binding_rules


# ── RSK_SECTOR ─────────────────────────────────────────────────────────────────

def test_sector_cap_hard_rejects_at_limit():
    # max_sector_weight = 35% of 50000 = 17500. BBB (same sector) already
    # worth 18000 -> remaining <= 0 -> AAA buy is hard-rejected.
    positions = {"BBB": Position("BBB", 600, Decimal("30.00"), _D)}
    state = _state(nav=Decimal("50000"), positions=positions)
    ctx = _ctx(listed=("AAA", "BBB"), sector={"AAA": "TECH", "BBB": "TECH"})
    decision = _ENGINE.apply(_order(100), state, ctx)
    assert decision.approved_qty == 0
    assert "RSK_SECTOR" in decision.binding_rules


def test_sector_cap_resizes_order_near_limit():
    # remaining sector room = 17500 - 15000 = 2500 THB -> 72 shares -> lot 0
    positions = {"BBB": Position("BBB", 500, Decimal("30.00"), _D)}
    state = _state(nav=Decimal("50000"), positions=positions, cash=Decimal("50000"))
    ctx = _ctx(listed=("AAA", "BBB"), sector={"AAA": "TECH", "BBB": "TECH"})
    decision = _ENGINE.apply(_order(1000), state, ctx)
    assert "RSK_SECTOR" in decision.binding_rules


# ── RSK_CASH: zero ref_price with negative available cash ─────────────────────

def test_cash_rule_zero_qty_when_ref_price_is_zero():
    # nav=0 so the position-weight/sector blocks (which divide by ref_price)
    # are skipped entirely; only the cash rule is exercised.
    state = _state(nav=Decimal("0"), cash=Decimal("-500"))
    decision = _ENGINE.apply(_order(100, price="0"), state, _ctx())
    assert decision.approved_qty == 0
    assert "RSK_CASH" in decision.binding_rules


# ── Sell qty capped at position qty, and odd-lot exit allowance ───────────────

def test_sell_qty_capped_at_position_qty():
    positions = {"AAA": Position("AAA", 100, Decimal("34.50"), _D)}
    state = _state(positions=positions)
    decision = _ENGINE.apply(_order(200, side=Side.SELL), state, _ctx())
    assert decision.approved_qty == 100
    assert "RSK_NO_SHORT" in decision.binding_rules


def test_sell_allows_odd_lot_full_exit():
    # 50-share position is smaller than one 100-share lot; lot-rounding would
    # floor it to 0, but a full exit of an odd lot must still be allowed.
    positions = {"AAA": Position("AAA", 50, Decimal("34.50"), _D)}
    state = _state(positions=positions)
    decision = _ENGINE.apply(_order(50, side=Side.SELL), state, _ctx())
    assert decision.approved_qty == 50


# ── check_portfolio: no NAV means no breaches ─────────────────────────────────

def test_check_portfolio_returns_empty_when_nav_zero():
    state = _state(nav=Decimal("0"), positions={"AAA": Position("AAA", 100, Decimal("34.50"), _D)})
    assert _ENGINE.check_portfolio(state, _ctx()) == []


def test_check_portfolio_skips_stop_loss_for_zero_avg_cost():
    # avg_cost <= 0 skips the stop-loss branch for that position without error
    positions = {"AAA": Position("AAA", 100, Decimal("0"), _D)}
    state = _state(nav=Decimal("50000"), positions=positions)
    breaches = _ENGINE.check_portfolio(state, _ctx())
    assert not any(b.rule_id == "RSK_STOP_LOSS" for b in breaches)


def test_check_portfolio_detects_drawdown_breach():
    state = _state(nav=Decimal("37000"), peak_nav=Decimal("50000"))
    breaches = _ENGINE.check_portfolio(state, _ctx())
    assert any(b.rule_id == "RSK_DRAWDOWN" for b in breaches)


def test_check_portfolio_skips_drawdown_when_no_peak():
    state = _state(nav=Decimal("50000"), peak_nav=Decimal("0"))
    breaches = _ENGINE.check_portfolio(state, _ctx())
    assert not any(b.rule_id == "RSK_DRAWDOWN" for b in breaches)


def test_check_portfolio_detects_sector_breach():
    # Two positions in the same sector together exceed the 35% sector cap.
    positions = {
        "AAA": Position("AAA", 300, Decimal("34.50"), _D),
        "BBB": Position("BBB", 300, Decimal("34.50"), _D),
    }
    state = _state(nav=Decimal("50000"), positions=positions)
    ctx = MarketContext(
        trade_date=_D,
        prev_close={"AAA": Decimal("34.50"), "BBB": Decimal("34.50")},
        bars={},
        halted=frozenset(),
        adv_20={},
        sector={"AAA": "TECH", "BBB": "TECH"},
        listed=frozenset(["AAA", "BBB"]),
    )
    breaches = _ENGINE.check_portfolio(state, ctx)
    assert any(b.rule_id == "RSK_SECTOR" for b in breaches)
