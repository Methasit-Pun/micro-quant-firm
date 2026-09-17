"""Backtest-layer shared types."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from mqf.market.costs import CostBreakdown
from mqf.market.types import Side


@dataclass(frozen=True)
class Fill:
    symbol: str
    side: Side
    qty: int
    price: Decimal           # tick-valid fill price
    costs: CostBreakdown
    unfilled_qty: int
    reason: str | None       # None = fully filled


@dataclass(frozen=True)
class CorporateAction:
    symbol: str
    ex_date: date
    pay_date: date | None    # None for stock events (split, stock div)
    action_type: Literal["cash_dividend", "stock_dividend", "split", "delisting"]
    amount: Decimal          # cash/share, split ratio (2.0=2-for-1), or delisting haircut


@dataclass(frozen=True)
class LedgerSnapshot:
    date: date
    cash: Decimal
    settled_cash: Decimal
    nav: Decimal
    positions: Mapping[str, tuple[int, Decimal]]   # symbol -> (qty, avg_cost)
    realised_pnl: Decimal
    unrealised_pnl: Decimal
    dividends_net: Decimal
    total_costs: Decimal


@dataclass
class TransactionRecord:
    date: date
    event_type: str   # fill_buy, fill_sell, dividend, split, mark_to_market, delisting
    symbol: str | None
    amount: Decimal
    description: str


@dataclass(frozen=True)
class DateWindow:
    start: date
    end: date


@dataclass(frozen=True)
class TargetWeight:
    symbol: str
    weight: Decimal
    score: Decimal   # for priority when cash is short


@dataclass(frozen=True)
class ConstructionResult:
    orders: tuple[Any, ...]  # tuple[ProposedOrder, ...] — avoids circular import
    unfilled_targets: Mapping[str, str]   # symbol -> reason
    projected_cash: Decimal
    projected_weights: Mapping[str, Decimal]
