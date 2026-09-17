"""E1 golden tests: hand-computed cost breakdowns for the SET retail account.

All expected values were computed by hand per docs/tasks/E1-cost-model.md and
cross-checked against the component formulas in that document.
"""

from __future__ import annotations

import ast
import inspect
import warnings
from datetime import date
from decimal import Decimal

import pytest

import mqf.market.costs as _costs_module
from mqf.config.schema import CostConfig
from mqf.market.costs import (
    CostBreakdown,
    breakeven_move_pct,
    cost_of_day,
    cost_of_side,
    min_economic_notional,
    round_trip_cost_bps,
)
from mqf.market.types import Side

_CFG = CostConfig.model_validate({
    "commission_rate": "0.00157",
    "commission_min_thb": "50",
    "min_commission_basis": "per_trade",
    "trading_fee_rate": "0.00005",
    "clearing_fee_rate": "0.00001",
    "regulatory_fee_rate": "0.00001",
    "vat_rate": "0.07",
    "vat_applies_to": ["commission"],
    "source_note": "test fixture — not for production use",
    "verified_on": "2026-01-01",
})

_CFG_PER_DAY = CostConfig.model_validate({
    "commission_rate": "0.00157",
    "commission_min_thb": "50",
    "min_commission_basis": "per_day",
    "trading_fee_rate": "0.00005",
    "clearing_fee_rate": "0.00001",
    "regulatory_fee_rate": "0.00001",
    "vat_rate": "0.07",
    "vat_applies_to": ["commission"],
    "source_note": "test fixture — not for production use",
    "verified_on": "2026-01-01",
})


# ── Golden: 1000 shares at 34.50 THB BUY ─────────────────────────────────────

def test_buy_1000_at_34_50_gross():
    bd = cost_of_side(1000, Decimal("34.50"), Side.BUY, _CFG)
    assert bd.gross == Decimal("34500.00")


def test_buy_1000_at_34_50_commission_not_minimum():
    bd = cost_of_side(1000, Decimal("34.50"), Side.BUY, _CFG)
    assert bd.commission == Decimal("54.17")
    assert bd.commission_is_minimum is False


def test_buy_1000_at_34_50_fees():
    bd = cost_of_side(1000, Decimal("34.50"), Side.BUY, _CFG)
    assert bd.trading_fee == Decimal("1.73")
    assert bd.clearing_fee == Decimal("0.35")
    assert bd.regulatory_fee == Decimal("0.35")


def test_buy_1000_at_34_50_vat():
    bd = cost_of_side(1000, Decimal("34.50"), Side.BUY, _CFG)
    assert bd.vat == Decimal("3.79")


def test_buy_1000_at_34_50_total_cost():
    bd = cost_of_side(1000, Decimal("34.50"), Side.BUY, _CFG)
    assert bd.total_cost == Decimal("60.39")


def test_buy_1000_at_34_50_net_cash_flow():
    bd = cost_of_side(1000, Decimal("34.50"), Side.BUY, _CFG)
    assert bd.net_cash_flow == Decimal("-34560.39")


def test_buy_1000_at_34_50_cost_bps():
    bd = cost_of_side(1000, Decimal("34.50"), Side.BUY, _CFG)
    assert bd.cost_bps == Decimal("17.50")


# ── Golden: 1000 shares at 34.50 THB SELL ────────────────────────────────────

def test_sell_1000_at_34_50_net_cash_flow():
    bd = cost_of_side(1000, Decimal("34.50"), Side.SELL, _CFG)
    assert bd.net_cash_flow == Decimal("34439.61")


def test_sell_1000_at_34_50_same_costs_as_buy():
    buy = cost_of_side(1000, Decimal("34.50"), Side.BUY, _CFG)
    sell = cost_of_side(1000, Decimal("34.50"), Side.SELL, _CFG)
    assert buy.total_cost == sell.total_cost


# ── Minimum commission ────────────────────────────────────────────────────────

def test_small_order_triggers_minimum_commission():
    # 1 share at 2000 THB: raw commission = 3.14, below 50 THB minimum
    bd = cost_of_side(1, Decimal("2000.00"), Side.BUY, _CFG)
    assert bd.commission == Decimal("50.00")
    assert bd.commission_is_minimum is True


def test_small_order_minimum_commission_cost_breakdown():
    bd = cost_of_side(1, Decimal("2000.00"), Side.BUY, _CFG)
    assert bd.trading_fee == Decimal("0.10")
    assert bd.clearing_fee == Decimal("0.02")
    assert bd.regulatory_fee == Decimal("0.02")
    assert bd.vat == Decimal("3.50")
    assert bd.total_cost == Decimal("53.64")


# ── per_day minimum: charged once across three same-day orders ────────────────

def test_per_day_minimum_applied_once():
    orders = [
        (100, Decimal("50.00"), Side.BUY),
        (100, Decimal("50.00"), Side.BUY),
        (100, Decimal("50.00"), Side.BUY),
    ]
    bds = cost_of_day(orders, _CFG_PER_DAY)
    assert len(bds) == 3
    total_commission = sum(bd.commission for bd in bds)
    assert total_commission == Decimal("50.00")
    for bd in bds:
        assert bd.commission_is_minimum is True


def test_per_day_minimum_not_triggered_when_above():
    # 3 large orders whose raw commissions sum > 50
    orders = [
        (1000, Decimal("50.00"), Side.BUY),
        (1000, Decimal("50.00"), Side.BUY),
        (1000, Decimal("50.00"), Side.BUY),
    ]
    bds = cost_of_day(orders, _CFG_PER_DAY)
    for bd in bds:
        assert bd.commission_is_minimum is False


# ── Round-trip metrics ────────────────────────────────────────────────────────

def test_round_trip_cost_bps_in_prd_range():
    bps = round_trip_cost_bps(Decimal("34.50"), 1000, _CFG)
    # PRD constraint C1: round trip costs roughly 0.3–0.5% (30–50 bps)
    assert Decimal("30") <= bps <= Decimal("50"), f"round trip {bps} bps outside 30–50 range"


def test_round_trip_cost_bps_golden():
    bps = round_trip_cost_bps(Decimal("34.50"), 1000, _CFG)
    assert bps == Decimal("35.01")


def test_breakeven_move_pct():
    pct = breakeven_move_pct(Decimal("34.50"), 1000, _CFG)
    assert pct == Decimal("0.35")


# ── min_economic_notional ─────────────────────────────────────────────────────

def test_min_economic_notional_is_positive():
    n = min_economic_notional(_CFG, Decimal("50"))
    assert n > 0


def test_below_min_notional_cost_exceeds_threshold():
    n = min_economic_notional(_CFG, Decimal("50"))
    # A round trip on a notional half of min should cost more than 50 bps
    small_notional = n / 2
    shares = max(1, int(small_notional / Decimal("50")))
    bps = round_trip_cost_bps(Decimal("50.00"), shares, _CFG)
    assert bps > Decimal("50")


# ── Stale-config warning ──────────────────────────────────────────────────────

def test_stale_config_emits_warning():
    stale_cfg = CostConfig.model_validate({
        "commission_rate": "0.00157",
        "commission_min_thb": "50",
        "min_commission_basis": "per_trade",
        "trading_fee_rate": "0.00005",
        "clearing_fee_rate": "0.00001",
        "regulatory_fee_rate": "0.00001",
        "vat_rate": "0.07",
        "vat_applies_to": ["commission"],
        "source_note": "stale fixture",
        "verified_on": "2020-01-01",  # > 180 days ago
    })
    with warnings.catch_warnings(record=True) as w:
        warnings.simplefilter("always")
        cost_of_side(100, Decimal("50.00"), Side.BUY, stale_cfg)
    assert any("out of date" in str(warning.message).lower() or "verified_on" in str(warning.message) for warning in w)


# ── No float in the module (annotation-level check) ──────────────────────────

def test_no_float_names_in_costs_ast():
    """The AST of costs.py must contain no Name node with id='float'."""
    source = inspect.getsource(_costs_module)
    tree = ast.parse(source)
    float_nodes = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Name) and node.id == "float"
    ]
    assert not float_nodes, (
        f"Found 'float' identifier at lines: {[n.lineno for n in float_nodes]}"
    )
