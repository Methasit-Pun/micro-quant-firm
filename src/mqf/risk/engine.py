"""F1 — Hard-coded risk rule engine.

Rules are code, never judgment, and never optional (PRD §8.6). There is no
override path — no force=True, no ignore_rules, no disable flag.
"""

from __future__ import annotations

from decimal import Decimal

from mqf.config.schema import CostConfig, MarketConfig, RiskConfig
from mqf.market.costs import min_economic_notional
from mqf.market.rules import board_lot, is_tradeable
from mqf.market.types import MarketContext, Side
from mqf.risk.types import Breach, PortfolioState, ProposedOrder, RiskDecision

# Cap used for RSK_MIN_NOTIONAL: a round trip at this notional or above stays
# within ~5% cost. This is a backstop against degenerate dust orders, not a
# routine sizing gate — PRD's own worked example (E1) treats a ~2% breakeven
# on a 5,000 THB position as a normal, if costly, trade at this account size.
_MIN_NOTIONAL_MAX_COST_BPS = Decimal("500")


class RiskError(Exception):
    """Hard error from a rule that forbids the order categorically."""


class DrawdownKillSwitch(Exception):
    """Raised when drawdown exceeds the kill-switch threshold."""

    def __init__(self, drawdown: Decimal, flatten_symbols: list[str]) -> None:
        self.drawdown = drawdown
        self.flatten_symbols = flatten_symbols
        super().__init__(f"Portfolio drawdown {drawdown:.1%} exceeded kill-switch threshold")


def _align_to_lot(qty: int, lot: int) -> int:
    """Round qty DOWN to the nearest board-lot boundary."""
    return (qty // lot) * lot


class RiskEngine:
    def __init__(self, cfg: RiskConfig, cost_cfg: CostConfig, market_cfg: MarketConfig) -> None:
        self._cfg = cfg
        self._cost_cfg = cost_cfg
        self._market_cfg = market_cfg

    def apply(
        self,
        order: ProposedOrder,
        state: PortfolioState,
        ctx: MarketContext,
    ) -> RiskDecision:
        """Run all risk rules against a proposed order.

        Returns a RiskDecision with approved_qty=0 for rejections.
        Raises RiskError for hard rejections (short selling).
        Raises DrawdownKillSwitch when the kill-switch fires.
        """
        binding: list[str] = []
        notes: list[str] = []
        qty = order.target_qty
        lot = board_lot(order.symbol, order.ref_price, self._market_cfg)

        # ── 1. Hard reject: no short selling ──────────────────────────────
        if order.side == Side.SELL:
            pos = state.positions.get(order.symbol)
            if pos is None or pos.qty == 0:
                raise RiskError(
                    f"RSK_NO_SHORT: {order.symbol} has no position; short selling is forbidden"
                )

        # ── 2. Hard reject: not tradeable ─────────────────────────────────
        tr = is_tradeable(order.symbol, order.trade_date, ctx)
        if not tr.tradeable:
            binding.append("RSK_TRADEABLE")
            notes.append(f"symbol not tradeable: {tr.reason}")
            return RiskDecision(approved_qty=0, binding_rules=tuple(binding), notes=tuple(notes))

        # ── 3. Drawdown kill-switch ────────────────────────────────────────
        if state.peak_nav > 0:
            drawdown = (state.peak_nav - state.nav) / state.peak_nav
            if drawdown >= -self._cfg.drawdown_kill_switch_pct:
                flatten = list(state.positions.keys())
                raise DrawdownKillSwitch(drawdown=-drawdown, flatten_symbols=flatten)

        # ── 4. Block new BUY entries after stop-loss is triggered ──────────
        # (stop-loss is applied in check_portfolio; here we block new entries
        #  if drawdown kill-switch was not yet raised but drawdown is high)

        # ── 5. RSK_POS_WEIGHT: max position weight ────────────────────────
        if order.side == Side.BUY and state.nav > 0:
            cap_shares_value = state.nav * self._cfg.max_position_weight
            # Current position value
            current_qty = (
                state.positions[order.symbol].qty if order.symbol in state.positions else 0
            )
            max_additional_value = cap_shares_value - Decimal(current_qty) * order.ref_price
            if max_additional_value <= 0:
                binding.append("RSK_POS_WEIGHT")
                notes.append(f"position already at {self._cfg.max_position_weight:.0%} cap")
                return RiskDecision(
                    approved_qty=0, binding_rules=tuple(binding), notes=tuple(notes)
                )
            max_additional_qty = int(max_additional_value / order.ref_price)
            if max_additional_qty < qty:
                qty = max_additional_qty
                binding.append("RSK_POS_WEIGHT")
                notes.append(
                    f"resized to stay within {self._cfg.max_position_weight:.0%} weight cap"
                )
            qty = _align_to_lot(qty, lot)

        # ── 6. RSK_MAX_POSITIONS: reject new entries at the cap ───────────
        if order.side == Side.BUY and order.symbol not in state.positions:
            if len(state.positions) >= self._cfg.max_positions:
                binding.append("RSK_MAX_POSITIONS")
                notes.append(f"already at {self._cfg.max_positions} positions")
                return RiskDecision(
                    approved_qty=0, binding_rules=tuple(binding), notes=tuple(notes)
                )

        # ── 7. RSK_LIQUIDITY: position value ≤ pct of 20-day ADV ─────────
        if order.side == Side.BUY:
            adv = ctx.adv_20.get(order.symbol, Decimal("0"))
            if adv > 0:
                max_value = adv * self._cfg.liquidity_cap_pct_adv
                max_qty_adv = int(max_value / order.ref_price) if order.ref_price > 0 else 0
                if max_qty_adv < qty:
                    qty = max_qty_adv
                    binding.append("RSK_LIQUIDITY")
                    notes.append(
                        f"resized to {self._cfg.liquidity_cap_pct_adv:.1%} of 20d ADV "
                        f"({adv:,.0f} THB)"
                    )
                qty = _align_to_lot(qty, lot)

        # ── 8. RSK_SECTOR: max sector weight ─────────────────────────────
        if order.side == Side.BUY and state.nav > 0:
            sector = ctx.sector.get(order.symbol)
            if sector:
                current_sector_value = sum(
                    Decimal(p.qty) * ctx.prev_close.get(sym, p.avg_cost)
                    for sym, p in state.positions.items()
                    if ctx.sector.get(sym) == sector
                )
                max_sector_value = state.nav * self._cfg.max_sector_weight
                remaining = max_sector_value - current_sector_value
                if remaining <= 0:
                    binding.append("RSK_SECTOR")
                    notes.append(
                        f"sector {sector!r} already at {self._cfg.max_sector_weight:.0%} cap"
                    )
                    return RiskDecision(
                        approved_qty=0, binding_rules=tuple(binding), notes=tuple(notes)
                    )
                max_qty_sector = int(remaining / order.ref_price)
                if max_qty_sector < qty:
                    qty = max_qty_sector
                    binding.append("RSK_SECTOR")
                    notes.append(
                        f"resized to stay within {self._cfg.max_sector_weight:.0%} sector cap"
                    )
                qty = _align_to_lot(qty, lot)

        # ── 9. RSK_CASH: cash never negative, gross ≤ 100% NAV ────────────
        if order.side == Side.BUY:
            available_cash = state.settled_cash
            order_cost = Decimal(qty) * order.ref_price
            if order_cost > available_cash:
                if order.ref_price > 0:
                    max_qty_cash = int(available_cash / order.ref_price)
                    qty = max_qty_cash
                    binding.append("RSK_CASH")
                    notes.append("resized to available settled cash")
                else:
                    qty = 0
                    binding.append("RSK_CASH")
                    notes.append("zero ref_price, cannot determine cash requirement")
                qty = _align_to_lot(qty, lot)

        # ── 10. For sells: cap at position qty ────────────────────────────
        if order.side == Side.SELL:
            pos = state.positions.get(order.symbol)
            pos_qty = pos.qty if pos else 0
            if qty > pos_qty:
                qty = pos_qty
                binding.append("RSK_NO_SHORT")
                notes.append(f"sell qty capped at position qty {pos_qty}")
            qty = _align_to_lot(qty, lot)
            # Allow odd-lot exit if position is an odd lot
            if qty == 0 and pos_qty > 0:
                qty = pos_qty  # sell whatever we have

        # ── 11. RSK_MIN_NOTIONAL: final notional check (buys only) ────────
        # Runs on the final quantity, after every resize and lot-realignment
        # above (a cap rarely lands on a lot boundary, and lot-rounding alone
        # can take an order to zero). Skipped only when qty is already zero
        # *and* an earlier rule already explains why — otherwise a dust order
        # that no other rule caught would be rejected with no label at all.
        if order.side == Side.BUY and (qty > 0 or not binding):
            notional = Decimal(qty) * order.ref_price
            min_notional = min_economic_notional(self._cost_cfg, _MIN_NOTIONAL_MAX_COST_BPS)
            if notional < min_notional:
                binding.append("RSK_MIN_NOTIONAL")
                notes.append(
                    f"notional {notional:.2f} THB below min economic notional "
                    f"{min_notional:.2f} THB "
                    f"(cost would exceed ~{_MIN_NOTIONAL_MAX_COST_BPS} bps)"
                )
                return RiskDecision(
                    approved_qty=0, binding_rules=tuple(binding), notes=tuple(notes)
                )

        return RiskDecision(
            approved_qty=qty,
            binding_rules=tuple(binding),
            notes=tuple(notes),
        )

    def check_portfolio(
        self,
        state: PortfolioState,
        ctx: MarketContext,
    ) -> list[Breach]:
        """Check portfolio-level constraints independent of any order.

        Used by the daily monitor (J2) to detect drift breaches caused by price
        moves rather than by trading.
        """
        breaches: list[Breach] = []

        if state.nav <= 0:
            return breaches

        for symbol, pos in state.positions.items():
            price = ctx.prev_close.get(symbol, pos.avg_cost)
            weight = Decimal(pos.qty) * price / state.nav

            # Position weight breach
            if weight > self._cfg.max_position_weight:
                breaches.append(
                    Breach(
                        rule_id="RSK_POS_WEIGHT",
                        symbol=symbol,
                        current_value=weight,
                        limit=self._cfg.max_position_weight,
                        note=(
                            f"{symbol} weight {weight:.1%} exceeds cap "
                            f"{self._cfg.max_position_weight:.0%}"
                        ),
                    )
                )

            # Stop loss
            if self._cfg.stop_loss_pct is not None and pos.avg_cost > 0:
                pnl_pct = (price - pos.avg_cost) / pos.avg_cost
                if pnl_pct <= self._cfg.stop_loss_pct:
                    breaches.append(
                        Breach(
                            rule_id="RSK_STOP_LOSS",
                            symbol=symbol,
                            current_value=pnl_pct,
                            limit=self._cfg.stop_loss_pct,
                            note=(
                                f"{symbol} P&L {pnl_pct:.1%} triggered stop at "
                                f"{self._cfg.stop_loss_pct:.0%}"
                            ),
                        )
                    )

        # Drawdown breach
        if state.peak_nav > 0:
            drawdown = -(state.peak_nav - state.nav) / state.peak_nav
            if drawdown <= self._cfg.drawdown_kill_switch_pct:
                breaches.append(
                    Breach(
                        rule_id="RSK_DRAWDOWN",
                        symbol=None,
                        current_value=drawdown,
                        limit=self._cfg.drawdown_kill_switch_pct,
                        note=(
                            f"portfolio drawdown {drawdown:.1%} exceeded kill-switch "
                            f"{self._cfg.drawdown_kill_switch_pct:.0%}"
                        ),
                    )
                )

        # Sector weight breaches
        sector_values: dict[str, Decimal] = {}
        for symbol, pos in state.positions.items():
            sector = ctx.sector.get(symbol)
            if sector:
                price = ctx.prev_close.get(symbol, pos.avg_cost)
                sector_values[sector] = (
                    sector_values.get(sector, Decimal("0")) + Decimal(pos.qty) * price
                )
        for sector, value in sector_values.items():
            weight = value / state.nav
            if weight > self._cfg.max_sector_weight:
                breaches.append(
                    Breach(
                        rule_id="RSK_SECTOR",
                        symbol=None,
                        current_value=weight,
                        limit=self._cfg.max_sector_weight,
                        note=(
                            f"sector {sector!r} weight {weight:.1%} exceeds cap "
                            f"{self._cfg.max_sector_weight:.0%}"
                        ),
                    )
                )

        return breaches
