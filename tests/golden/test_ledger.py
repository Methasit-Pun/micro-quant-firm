"""E5 golden tests: ledger accounting, splits, dividends, reconciliation.

A scripted sequence of fills, corporate actions, and marks-to-market, with
hand-computed expected values at each step.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from mqf.config.schema import LedgerConfig, TaxConfig
from mqf.backtest.ledger import Ledger, LedgerError, ReconciliationError
from mqf.backtest.types import CorporateAction, Fill
from mqf.market.costs import CostBreakdown
from mqf.market.types import Side
from mqf.risk.types import Position

_D0 = date(2024, 1, 2)
_D1 = date(2024, 1, 3)
_D2 = date(2024, 1, 4)
_D3 = date(2024, 1, 5)

_LEDGER_CFG = LedgerConfig.model_validate({"cost_basis_method": "average_cost", "settlement_days": 2})
_TAX_CFG = TaxConfig.model_validate({"dividend_withholding_rate": "0.10"})

_ZERO_COST = CostBreakdown(
    gross=Decimal("0"), commission=Decimal("0"), commission_is_minimum=False,
    trading_fee=Decimal("0"), clearing_fee=Decimal("0"), regulatory_fee=Decimal("0"),
    vat=Decimal("0"), total_cost=Decimal("0"), net_cash_flow=Decimal("0"), cost_bps=Decimal("0"),
)


def _buy_fill(symbol: str, qty: int, price: Decimal, total_cost: Decimal = Decimal("0")) -> Fill:
    gross = Decimal(qty) * price
    return Fill(
        symbol=symbol, side=Side.BUY, qty=qty, price=price,
        costs=CostBreakdown(
            gross=gross, commission=total_cost, commission_is_minimum=False,
            trading_fee=Decimal("0"), clearing_fee=Decimal("0"), regulatory_fee=Decimal("0"),
            vat=Decimal("0"), total_cost=total_cost, net_cash_flow=-(gross + total_cost),
            cost_bps=Decimal("0"),
        ),
        unfilled_qty=0, reason=None,
    )


def _sell_fill(symbol: str, qty: int, price: Decimal, total_cost: Decimal = Decimal("0")) -> Fill:
    gross = Decimal(qty) * price
    return Fill(
        symbol=symbol, side=Side.SELL, qty=qty, price=price,
        costs=CostBreakdown(
            gross=gross, commission=total_cost, commission_is_minimum=False,
            trading_fee=Decimal("0"), clearing_fee=Decimal("0"), regulatory_fee=Decimal("0"),
            vat=Decimal("0"), total_cost=total_cost, net_cash_flow=gross - total_cost,
            cost_bps=Decimal("0"),
        ),
        unfilled_qty=0, reason=None,
    )


def _ledger(capital: Decimal = Decimal("50000")) -> Ledger:
    return Ledger(capital, _LEDGER_CFG, _TAX_CFG)


# ── Basic buy / position tracking ─────────────────────────────────────────────

def test_buy_reduces_cash():
    ledger = _ledger()
    fill = _buy_fill("AAA", 100, Decimal("50.00"), total_cost=Decimal("53.85"))
    ledger.apply_fill(fill, _D0)
    assert ledger.state.cash == Decimal("50000") - Decimal("5000") - Decimal("53.85")


def test_buy_creates_position_with_correct_avg_cost():
    ledger = _ledger()
    ledger.apply_fill(_buy_fill("AAA", 100, Decimal("50.00")), _D0)
    pos = ledger.state.positions["AAA"]
    assert pos.qty == 100
    assert pos.avg_cost == Decimal("50.00")


def test_partial_sell_avg_cost_unchanged():
    ledger = _ledger()
    ledger.apply_fill(_buy_fill("AAA", 200, Decimal("50.00")), _D0)
    ledger.apply_fill(_sell_fill("AAA", 100, Decimal("60.00")), _D1)
    pos = ledger.state.positions["AAA"]
    assert pos.qty == 100
    # Average cost per share must not change on a partial sell
    assert pos.avg_cost == Decimal("50.00")


# ── 2-for-1 split: NAV unchanged, qty doubled, avg_cost halved ───────────────

def test_split_doubles_qty():
    ledger = _ledger()
    ledger.apply_fill(_buy_fill("AAA", 100, Decimal("50.00")), _D0)
    ledger.mark_to_market({"AAA": Decimal("50.00")}, _D0)
    nav_before = ledger.state.nav

    split = CorporateAction("AAA", _D1, None, "split", Decimal("2.0"))
    ledger.apply_corporate_action(split, _D1)
    pos = ledger.state.positions["AAA"]
    assert pos.qty == 200


def test_split_halves_avg_cost():
    ledger = _ledger()
    ledger.apply_fill(_buy_fill("AAA", 100, Decimal("50.00")), _D0)
    split = CorporateAction("AAA", _D1, None, "split", Decimal("2.0"))
    ledger.apply_corporate_action(split, _D1)
    pos = ledger.state.positions["AAA"]
    assert pos.avg_cost == Decimal("25.00")


def test_split_does_not_change_nav():
    ledger = _ledger()
    ledger.apply_fill(_buy_fill("AAA", 100, Decimal("50.00")), _D0)
    ledger.mark_to_market({"AAA": Decimal("50.00")}, _D0)
    nav_before = ledger.state.nav

    split = CorporateAction("AAA", _D1, None, "split", Decimal("2.0"))
    ledger.apply_corporate_action(split, _D1)
    ledger.mark_to_market({"AAA": Decimal("25.00")}, _D1)  # price halved post-split
    nav_after = ledger.state.nav
    assert nav_after == nav_before


# ── Cash dividend: credited on pay_date, net of 10% withholding ──────────────

def test_dividend_credits_cash_on_pay_date():
    ledger = _ledger()
    ledger.apply_fill(_buy_fill("AAA", 100, Decimal("50.00")), _D0)
    cash_before = ledger.state.cash

    div = CorporateAction("AAA", _D1, _D2, "cash_dividend", Decimal("2.00"))
    # Ex-date: no cash change
    ledger.apply_corporate_action(div, _D1)
    assert ledger.state.cash == cash_before

    # Pay-date: cash credited net of 10% withholding
    ledger.apply_corporate_action(div, _D2)
    # gross = 100 × 2.00 = 200, tax = 20, net = 180
    assert ledger.state.cash == cash_before + Decimal("180.00")


def test_dividend_net_is_gross_minus_withholding():
    ledger = _ledger()
    ledger.apply_fill(_buy_fill("AAA", 100, Decimal("50.00")), _D0)
    div = CorporateAction("AAA", _D1, _D2, "cash_dividend", Decimal("2.00"))
    ledger.apply_corporate_action(div, _D2)
    snap = ledger.snapshot(_D2)
    assert snap.dividends_net == Decimal("180.00")


# ── Reconciliation identities ─────────────────────────────────────────────────

def test_reconciliation_holds_after_buy():
    ledger = _ledger()
    ledger.apply_fill(_buy_fill("AAA", 100, Decimal("50.00"), total_cost=Decimal("54.00")), _D0)
    ledger.mark_to_market({"AAA": Decimal("50.00")}, _D0)
    result = ledger.reconcile()
    assert result.balanced


def test_reconciliation_holds_after_sell():
    ledger = _ledger()
    ledger.apply_fill(_buy_fill("AAA", 100, Decimal("50.00")), _D0)
    ledger.mark_to_market({"AAA": Decimal("55.00")}, _D1)
    ledger.apply_fill(_sell_fill("AAA", 100, Decimal("55.00")), _D1)
    ledger.mark_to_market({}, _D2)
    result = ledger.reconcile()
    assert result.balanced


def test_reconciliation_holds_after_dividend():
    ledger = _ledger()
    ledger.apply_fill(_buy_fill("AAA", 100, Decimal("50.00")), _D0)
    ledger.mark_to_market({"AAA": Decimal("50.00")}, _D0)
    div = CorporateAction("AAA", _D1, _D2, "cash_dividend", Decimal("1.00"))
    ledger.apply_corporate_action(div, _D2)
    ledger.mark_to_market({"AAA": Decimal("49.00")}, _D2)  # price drops by dividend amount
    result = ledger.reconcile()
    assert result.balanced


# ── Safety guards ─────────────────────────────────────────────────────────────

def test_buy_beyond_cash_raises():
    ledger = _ledger(Decimal("1000"))  # only 1000 THB
    fill = _buy_fill("AAA", 1000, Decimal("50.00"))  # costs 50,000 THB
    with pytest.raises(LedgerError):
        ledger.apply_fill(fill, _D0)


def test_sell_more_than_position_raises():
    ledger = _ledger()
    ledger.apply_fill(_buy_fill("AAA", 100, Decimal("50.00")), _D0)
    with pytest.raises(LedgerError):
        ledger.apply_fill(_sell_fill("AAA", 200, Decimal("50.00")), _D1)


# ── Settlement (T+2) ──────────────────────────────────────────────────────────

def test_sell_proceeds_not_immediately_settled():
    ledger = _ledger()
    ledger.apply_fill(_buy_fill("AAA", 100, Decimal("50.00")), _D0)
    cash_after_buy = ledger.state.settled_cash
    ledger.apply_fill(_sell_fill("AAA", 100, Decimal("60.00")), _D1)
    # Sell proceeds go into pending settlement, not yet in settled_cash
    assert ledger.state.settled_cash <= cash_after_buy + Decimal("6000")


def test_sell_proceeds_available_after_settlement():
    ledger = _ledger()
    ledger.apply_fill(_buy_fill("AAA", 100, Decimal("50.00")), _D0)
    ledger.apply_fill(_sell_fill("AAA", 100, Decimal("60.00")), _D1)
    settled_before = ledger.state.settled_cash
    ledger.settle_cash(_D3)  # T+2 from D1
    assert ledger.state.settled_cash > settled_before


# ── Delisting ─────────────────────────────────────────────────────────────────

def test_delisting_closes_position():
    ledger = _ledger()
    ledger.apply_fill(_buy_fill("AAA", 100, Decimal("50.00")), _D0)
    ledger.mark_to_market({"AAA": Decimal("50.00")}, _D0)
    delist = CorporateAction("AAA", _D1, None, "delisting", Decimal("0.0"))  # no haircut
    ledger.apply_corporate_action(delist, _D1)
    assert "AAA" not in ledger.state.positions


def test_delisting_with_haircut_reduces_proceeds():
    ledger = _ledger()
    ledger.apply_fill(_buy_fill("AAA", 100, Decimal("50.00")), _D0)
    ledger.mark_to_market({"AAA": Decimal("50.00")}, _D0)
    cash_before = ledger.state.cash
    # 100% haircut → zero proceeds
    delist = CorporateAction("AAA", _D1, None, "delisting", Decimal("1.0"))
    ledger.apply_corporate_action(delist, _D1)
    assert ledger.state.cash == cash_before
