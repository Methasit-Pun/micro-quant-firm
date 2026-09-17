"""E5 — Cash and position ledger.

Tracks cash, positions (average cost), realised/unrealised P&L, dividends, and
corporate actions. Daily reconciliation raises if NAV doesn't balance.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from mqf.backtest.types import CorporateAction, Fill, LedgerSnapshot, TransactionRecord
from mqf.config.schema import LedgerConfig, TaxConfig
from mqf.market.types import Side
from mqf.risk.types import PortfolioState, Position

_CENT = Decimal("0.01")
_ZERO = Decimal("0")


def _r(v: Decimal) -> Decimal:
    return v.quantize(_CENT, rounding=ROUND_HALF_UP)


class LedgerError(Exception):
    pass


class ReconciliationError(LedgerError):
    pass


@dataclass(frozen=True)
class ReconciliationResult:
    balanced: bool
    nav_by_positions: Decimal
    nav_by_flows: Decimal
    discrepancy: Decimal


class Ledger:
    def __init__(
        self,
        initial_capital: Decimal,
        cfg: LedgerConfig,
        tax_cfg: TaxConfig,
    ) -> None:
        self._cfg = cfg
        self._tax_cfg = tax_cfg
        self._initial_capital = initial_capital
        self._cash = initial_capital
        self._settled_cash = initial_capital
        self._positions: dict[str, Position] = {}
        self._nav = initial_capital
        self._peak_nav = initial_capital
        self._realised_pnl = _ZERO
        self._unrealised_pnl = _ZERO
        self._dividends_net = _ZERO
        self._total_costs = _ZERO
        self._last_prices: dict[str, Decimal] = {}
        self._transaction_log: list[TransactionRecord] = []
        # settlement queue: list of (settle_date, amount)
        self._pending_settlement: deque[tuple[date, Decimal]] = deque()

    @property
    def state(self) -> PortfolioState:
        return PortfolioState(
            cash=self._cash,
            settled_cash=self._settled_cash,
            positions=dict(self._positions),
            nav=self._nav,
            peak_nav=self._peak_nav,
            realised_pnl=self._realised_pnl,
        )

    def settle_cash(self, d: date) -> None:
        """Move pending settlement amounts that are due on or before `d` into settled_cash."""
        while self._pending_settlement and self._pending_settlement[0][0] <= d:
            _, amount = self._pending_settlement.popleft()
            self._settled_cash = _r(self._settled_cash + amount)

    def apply_fill(self, fill: Fill, d: date) -> None:
        if fill.qty == 0:
            return

        gross = Decimal(fill.qty) * fill.price
        total_cost = fill.costs.total_cost

        if fill.side == Side.BUY:
            cash_delta = -(gross + total_cost)
            if self._cash + cash_delta < -_CENT:
                raise LedgerError(
                    f"BUY of {fill.symbol} would result in negative cash "
                    f"(cash={self._cash:.2f}, required={gross + total_cost:.2f})"
                )
            self._cash = _r(self._cash + cash_delta)
            self._settled_cash = _r(self._settled_cash + cash_delta)
            self._total_costs = _r(self._total_costs + total_cost)

            # Update position (average cost)
            pos = self._positions.get(fill.symbol)
            if pos is None:
                new_avg = fill.price
                new_qty = fill.qty
                opened_on = d
            else:
                total_value = Decimal(pos.qty) * pos.avg_cost + gross
                new_qty = pos.qty + fill.qty
                new_avg = _r(total_value / Decimal(new_qty))
                opened_on = pos.opened_on
            self._positions[fill.symbol] = Position(
                symbol=fill.symbol,
                qty=new_qty,
                avg_cost=new_avg,
                opened_on=opened_on,
            )
            self._transaction_log.append(TransactionRecord(
                date=d,
                event_type="fill_buy",
                symbol=fill.symbol,
                amount=cash_delta,
                description=(
                    f"BUY {fill.qty} {fill.symbol} @ {fill.price:.2f}, cost={total_cost:.2f}"
                ),
            ))

        else:  # SELL
            pos = self._positions.get(fill.symbol)
            if pos is None or pos.qty < fill.qty:
                raise LedgerError(
                    f"SELL of {fill.qty} {fill.symbol} exceeds position "
                    f"({pos.qty if pos else 0} held)"
                )

            # Realise P&L at average cost — average cost per share does NOT change on partial sell
            cost_basis = _r(Decimal(fill.qty) * pos.avg_cost)
            proceeds = gross - total_cost
            realised = _r(proceeds - cost_basis)
            self._realised_pnl = _r(self._realised_pnl + realised)
            self._total_costs = _r(self._total_costs + total_cost)

            # T+2 settlement: proceeds go to pending queue
            settle_date = d + timedelta(days=self._cfg.settlement_days)
            self._pending_settlement.append((settle_date, proceeds))
            self._cash = _r(self._cash + proceeds)  # cash reflects immediately for NAV
            # settled_cash only increases on settle_date

            new_qty = pos.qty - fill.qty
            if new_qty == 0:
                del self._positions[fill.symbol]
            else:
                self._positions[fill.symbol] = Position(
                    symbol=fill.symbol,
                    qty=new_qty,
                    avg_cost=pos.avg_cost,  # avg cost per share unchanged
                    opened_on=pos.opened_on,
                )
            self._transaction_log.append(TransactionRecord(
                date=d,
                event_type="fill_sell",
                symbol=fill.symbol,
                amount=proceeds,
                description=(
                    f"SELL {fill.qty} {fill.symbol} @ {fill.price:.2f}, "
                    f"realised={realised:.2f}"
                ),
            ))

        if self._cash < -_CENT:
            raise LedgerError(f"Negative cash {self._cash:.2f} after fill")

    def apply_corporate_action(self, action: CorporateAction, d: date) -> None:
        if action.action_type == "cash_dividend":
            pos = self._positions.get(action.symbol)
            if pos is None or pos.qty == 0:
                return
            gross_div = _r(Decimal(pos.qty) * action.amount)
            tax = _r(gross_div * self._tax_cfg.dividend_withholding_rate)
            net_div = _r(gross_div - tax)
            if d == action.pay_date:
                # Credit on pay_date
                self._cash = _r(self._cash + net_div)
                self._settled_cash = _r(self._settled_cash + net_div)
                self._dividends_net = _r(self._dividends_net + net_div)
                self._transaction_log.append(TransactionRecord(
                    date=d,
                    event_type="dividend",
                    symbol=action.symbol,
                    amount=net_div,
                    description=(
                        f"Cash div {action.symbol}: gross={gross_div:.2f}, "
                        f"tax={tax:.2f}, net={net_div:.2f}"
                    ),
                ))

        elif action.action_type in ("stock_dividend", "split"):
            pos = self._positions.get(action.symbol)
            if pos is None or pos.qty == 0:
                return
            # action.amount = ratio (e.g. 2.0 for 2-for-1 split)
            new_qty = int(Decimal(pos.qty) * action.amount)
            if new_qty == 0:
                return
            # Average cost per share adjusts inversely so total cost basis is unchanged
            new_avg = _r(pos.avg_cost / action.amount)
            self._positions[action.symbol] = Position(
                symbol=action.symbol,
                qty=new_qty,
                avg_cost=new_avg,
                opened_on=pos.opened_on,
            )
            self._transaction_log.append(TransactionRecord(
                date=d,
                event_type="split" if action.action_type == "split" else "stock_dividend",
                symbol=action.symbol,
                amount=_ZERO,
                description=f"{action.action_type} {action.symbol}: ratio={action.amount}, "
                            f"qty {pos.qty}->{new_qty}, avg_cost {pos.avg_cost:.4f}->{new_avg:.4f}",
            ))

        elif action.action_type == "delisting":
            pos = self._positions.get(action.symbol)
            if pos is None or pos.qty == 0:
                return
            last_price = self._last_prices.get(action.symbol, pos.avg_cost)
            haircut = action.amount  # 0.0 to 1.0; 0.0 = full value, 1.0 = total loss
            exit_price = _r(last_price * (1 - haircut))
            gross = _r(Decimal(pos.qty) * exit_price)
            cost_basis = _r(Decimal(pos.qty) * pos.avg_cost)
            realised = _r(gross - cost_basis)
            self._realised_pnl = _r(self._realised_pnl + realised)
            self._cash = _r(self._cash + gross)
            self._settled_cash = _r(self._settled_cash + gross)
            del self._positions[action.symbol]
            self._transaction_log.append(TransactionRecord(
                date=d,
                event_type="delisting",
                symbol=action.symbol,
                amount=gross,
                description=f"DELISTING {action.symbol}: exit_price={exit_price:.2f}, "
                            f"haircut={float(haircut):.0%}, realised={realised:.2f}",
            ))

    def mark_to_market(self, prices: Mapping[str, Decimal], d: date) -> None:
        for symbol, price in prices.items():
            self._last_prices[symbol] = price

        unrealised = _ZERO
        for symbol, pos in self._positions.items():
            price = prices.get(symbol, self._last_prices.get(symbol, pos.avg_cost))
            unrealised = _r(unrealised + Decimal(pos.qty) * (price - pos.avg_cost))

        self._unrealised_pnl = unrealised
        self._nav = _r(
            self._cash
            + sum(
                Decimal(pos.qty) * prices.get(sym, self._last_prices.get(sym, pos.avg_cost))
                for sym, pos in self._positions.items()
            )
        )
        if self._nav > self._peak_nav:
            self._peak_nav = self._nav
        self._transaction_log.append(TransactionRecord(
            date=d,
            event_type="mark_to_market",
            symbol=None,
            amount=self._nav,
            description=f"NAV={self._nav:.2f}",
        ))

    def reconcile(self) -> ReconciliationResult:
        """Both NAV identities must hold to 0.01 THB."""
        nav_by_positions = _r(
            self._cash
            + sum(
                Decimal(pos.qty) * self._last_prices.get(sym, pos.avg_cost)
                for sym, pos in self._positions.items()
            )
        )
        nav_by_flows = _r(
            self._initial_capital
            + self._realised_pnl
            + self._unrealised_pnl
            + self._dividends_net
            - self._total_costs
        )
        discrepancy = abs(nav_by_positions - nav_by_flows)
        if discrepancy > _CENT:
            raise ReconciliationError(
                f"NAV mismatch: by_positions={nav_by_positions:.2f}, "
                f"by_flows={nav_by_flows:.2f}, diff={discrepancy:.4f}"
            )
        return ReconciliationResult(
            balanced=True,
            nav_by_positions=nav_by_positions,
            nav_by_flows=nav_by_flows,
            discrepancy=discrepancy,
        )

    def snapshot(self, d: date) -> LedgerSnapshot:
        return LedgerSnapshot(
            date=d,
            cash=self._cash,
            settled_cash=self._settled_cash,
            nav=self._nav,
            positions={
                sym: (pos.qty, pos.avg_cost)
                for sym, pos in self._positions.items()
            },
            realised_pnl=self._realised_pnl,
            unrealised_pnl=self._unrealised_pnl,
            dividends_net=self._dividends_net,
            total_costs=self._total_costs,
        )
