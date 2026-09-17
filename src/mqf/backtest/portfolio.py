"""F2 — Target weights to board-lot orders.

Sells before buys (so sell proceeds are available), lots always rounded down,
cash buffer reserved, turnover minimisation, deterministic tie-breaking.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from mqf.backtest.types import ConstructionResult, TargetWeight
from mqf.config.schema import MarketConfig, SizingConfig
from mqf.market.rules import board_lot, lots_affordable
from mqf.market.types import MarketContext, Side
from mqf.risk.engine import RiskEngine
from mqf.risk.types import PortfolioState, ProposedOrder


def _current_weight(symbol: str, state: PortfolioState, ctx: MarketContext) -> Decimal:
    pos = state.positions.get(symbol)
    if pos is None or state.nav == 0:
        return Decimal("0")
    price = ctx.prev_close.get(symbol, pos.avg_cost)
    return Decimal(pos.qty) * price / state.nav


def _within_tolerance(current: Decimal, target: Decimal, tolerance: Decimal) -> bool:
    if target == 0:
        return current == 0
    return abs(current - target) / abs(target) <= tolerance


def construct(
    targets: Sequence[TargetWeight],
    state: PortfolioState,
    ctx: MarketContext,
    risk: RiskEngine,
    cfg: SizingConfig,
    market_cfg: MarketConfig,
) -> ConstructionResult:
    """Turn target weights into a risk-checked, cash-constrained order list.

    Sells before buys; lot rounding always down; cash buffer reserved;
    turnover minimisation via rebalance_tolerance; deterministic tie-breaking.
    """
    orders: list[ProposedOrder] = []
    unfilled: dict[str, str] = {}

    target_symbols = {tw.symbol for tw in targets}
    nav = state.nav
    trade_date = ctx.trade_date

    if cfg.settlement_available_immediately:
        working_cash = state.cash
    else:
        working_cash = state.settled_cash

    cash_buffer = nav * cfg.cash_buffer_pct
    available_cash = working_cash - cash_buffer

    # ── 1. Sell exits: symbols not in targets ─────────────────────────────
    for symbol, pos in sorted(state.positions.items()):  # sorted for determinism
        if symbol in target_symbols:
            continue
        price = ctx.prev_close.get(symbol, pos.avg_cost)
        proposed = ProposedOrder(
            symbol=symbol,
            side=Side.SELL,
            target_qty=pos.qty,
            ref_price=price,
            trade_date=trade_date,
        )
        decision = risk.apply(proposed, state, ctx)
        if decision.approved_qty > 0:
            orders.append(
                ProposedOrder(
                    symbol=symbol,
                    side=Side.SELL,
                    target_qty=decision.approved_qty,
                    ref_price=price,
                    trade_date=trade_date,
                )
            )
            if cfg.settlement_available_immediately:
                available_cash += Decimal(decision.approved_qty) * price
        else:
            unfilled[symbol] = " | ".join(decision.binding_rules) or "risk_rejected"

    # ── 2. Partial sells: reduce oversized positions ───────────────────────
    for tw in targets:
        current_w = _current_weight(tw.symbol, state, ctx)
        if current_w <= tw.weight:
            continue
        if _within_tolerance(current_w, tw.weight, cfg.rebalance_tolerance):
            continue
        existing_pos = state.positions.get(tw.symbol)
        if existing_pos is None:
            continue
        price = ctx.prev_close.get(tw.symbol, existing_pos.avg_cost)
        lot = board_lot(tw.symbol, price, market_cfg)
        target_qty = int((nav * tw.weight) // (Decimal(lot) * price)) * lot
        sell_qty = ((existing_pos.qty - target_qty) // lot) * lot
        if sell_qty <= 0:
            continue
        proposed = ProposedOrder(
            symbol=tw.symbol,
            side=Side.SELL,
            target_qty=sell_qty,
            ref_price=price,
            trade_date=trade_date,
        )
        decision = risk.apply(proposed, state, ctx)
        if decision.approved_qty > 0:
            orders.append(
                ProposedOrder(
                    symbol=tw.symbol,
                    side=Side.SELL,
                    target_qty=decision.approved_qty,
                    ref_price=price,
                    trade_date=trade_date,
                )
            )
            if cfg.settlement_available_immediately:
                available_cash += Decimal(decision.approved_qty) * price

    # ── 3. Buy pass: descending score, ascending price, then symbol ────────
    buy_candidates = sorted(
        targets,
        key=lambda tw: (
            -tw.score,
            ctx.prev_close.get(tw.symbol, Decimal("999999")),
            tw.symbol,
        ),
    )

    for tw in buy_candidates:
        price = ctx.prev_close.get(tw.symbol, Decimal("0"))
        if price <= 0:
            unfilled[tw.symbol] = "no_price"
            continue

        current_w = _current_weight(tw.symbol, state, ctx)
        if _within_tolerance(current_w, tw.weight, cfg.rebalance_tolerance):
            continue

        existing_pos = state.positions.get(tw.symbol)
        current_qty = existing_pos.qty if existing_pos else 0
        lot = board_lot(tw.symbol, price, market_cfg)
        lot_cost = Decimal(lot) * price
        if lot_cost <= 0:
            unfilled[tw.symbol] = "zero_price"
            continue

        target_qty = int((nav * tw.weight) // lot_cost) * lot  # always floor
        buy_qty = target_qty - current_qty
        if buy_qty <= 0:
            continue

        # Cap by available cash — floor to lot
        affordable = lots_affordable(available_cash, price, tw.symbol, market_cfg)
        if affordable <= 0:
            unfilled[tw.symbol] = "insufficient_cash"
            continue
        buy_qty = min(buy_qty, affordable * lot)
        buy_qty = (buy_qty // lot) * lot
        if buy_qty <= 0:
            unfilled[tw.symbol] = "insufficient_cash"
            continue

        proposed = ProposedOrder(
            symbol=tw.symbol,
            side=Side.BUY,
            target_qty=buy_qty,
            ref_price=price,
            trade_date=trade_date,
        )
        decision = risk.apply(proposed, state, ctx)
        if decision.approved_qty > 0:
            orders.append(
                ProposedOrder(
                    symbol=tw.symbol,
                    side=Side.BUY,
                    target_qty=decision.approved_qty,
                    ref_price=price,
                    trade_date=trade_date,
                )
            )
            available_cash -= Decimal(decision.approved_qty) * price
        else:
            unfilled[tw.symbol] = " | ".join(decision.binding_rules) or "risk_rejected"

    # ── 4. Projected state ─────────────────────────────────────────────────
    projected_cash = available_cash + cash_buffer
    proj_qty: dict[str, int] = {s: p.qty for s, p in state.positions.items()}
    for o in orders:
        if o.side == Side.BUY:
            proj_qty[o.symbol] = proj_qty.get(o.symbol, 0) + o.target_qty
        else:
            proj_qty[o.symbol] = proj_qty.get(o.symbol, 0) - o.target_qty

    proj_pos_value = sum(
        Decimal(qty) * ctx.prev_close.get(sym, Decimal("0"))
        for sym, qty in proj_qty.items()
        if qty > 0
    )
    projected_nav = projected_cash + proj_pos_value
    projected_weights: dict[str, Decimal] = {}
    if projected_nav > 0:
        for sym, qty in proj_qty.items():
            if qty > 0:
                p = ctx.prev_close.get(sym, Decimal("0"))
                projected_weights[sym] = Decimal(qty) * p / projected_nav

    return ConstructionResult(
        orders=tuple(orders),
        unfilled_targets=unfilled,
        projected_cash=projected_cash,
        projected_weights=projected_weights,
    )
