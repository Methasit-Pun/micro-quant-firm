"""Risk-layer shared types.

Lives in risk/ so both risk/ and backtest/ can import them (risk is lower in
the layer hierarchy and backtest imports from risk).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from mqf.market.types import Side


@dataclass(frozen=True)
class Position:
    symbol: str
    qty: int
    avg_cost: Decimal   # per share
    opened_on: date


@dataclass
class PortfolioState:
    cash: Decimal
    settled_cash: Decimal
    positions: dict[str, Position]
    nav: Decimal
    peak_nav: Decimal      # running maximum NAV for drawdown calculation
    realised_pnl: Decimal


@dataclass(frozen=True)
class ProposedOrder:
    symbol: str
    side: Side
    target_qty: int      # shares, board-lot aligned
    ref_price: Decimal
    trade_date: date


@dataclass(frozen=True)
class ApprovedOrder:
    symbol: str
    side: Side
    approved_qty: int
    ref_price: Decimal
    trade_date: date
    binding_rules: tuple[str, ...]
    notes: tuple[str, ...]


@dataclass(frozen=True)
class RiskDecision:
    approved_qty: int              # 0 means rejected
    binding_rules: tuple[str, ...]  # rule IDs that resized or rejected, in application order
    notes: tuple[str, ...]


@dataclass(frozen=True)
class Breach:
    rule_id: str
    symbol: str | None
    current_value: Decimal
    limit: Decimal
    note: str
