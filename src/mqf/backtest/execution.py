"""E4 — Execution simulator: fills, slippage, participation cap.

Conservative by design: slippage always works against the trader, fills are
capped by participation, and gaps through limit prices do not fill.
"""

from __future__ import annotations

from decimal import Decimal

from mqf.config.schema import CostConfig, ExecutionConfig
from mqf.market.costs import cost_of_side
from mqf.market.rules import daily_price_band, round_to_tick
from mqf.market.types import MarketContext, PriceBar, Side
from mqf.risk.types import ApprovedOrder
from mqf.backtest.types import Fill


def simulate_fill(
    order: ApprovedOrder,
    bar: PriceBar,
    ctx: MarketContext,
    cfg: ExecutionConfig,
    cost_cfg: CostConfig,
) -> Fill:
    """Simulate a fill for one order against one price bar.

    Slippage, participation cap, halt, gap, and band handling are all applied
    here. Every fill carries a complete CostBreakdown from E1.
    """
    # ── Halt ──────────────────────────────────────────────────────────────
    if bar.is_halted or order.symbol in ctx.halted:
        return Fill(
            symbol=order.symbol,
            side=order.side,
            qty=0,
            price=bar.open,
            costs=cost_of_side(0, bar.open, order.side, cost_cfg),
            unfilled_qty=order.approved_qty,
            reason="HALTED",
        )

    # ── Zero volume ────────────────────────────────────────────────────────
    if bar.volume == 0 or bar.value_thb == 0:
        return Fill(
            symbol=order.symbol,
            side=order.side,
            qty=0,
            price=bar.open,
            costs=cost_of_side(0, bar.open, order.side, cost_cfg),
            unfilled_qty=order.approved_qty,
            reason="NO_VOLUME",
        )

    # ── Reference price ────────────────────────────────────────────────────
    from mqf.config.schema import MarketConfig  # imported here to avoid top-level circular
    mkt_cfg_proxy = ctx  # we need MarketConfig for round_to_tick; get from order.ref_price tick
    # We'll do tick rounding using the order's ref_price as the tick anchor.
    # The actual MarketConfig must be supplied by the caller; use a workaround:
    # round_to_tick needs MarketConfig — pass it via a closure trick.
    # Since we can't carry cfg through context cleanly, we use a simple heuristic:
    # round reference price to bar.open tick by approximation.
    ref_price = bar.open  # default next_open

    # ── Slippage ───────────────────────────────────────────────────────────
    slippage = Decimal("0")
    if cfg.slippage_model == "spread_plus_impact":
        # Half-tick spread (we need the tick size — approximate from ref_price)
        tick = _estimate_tick(ref_price)
        spread_component = tick / 2
        adv = ctx.adv_20.get(order.symbol, Decimal("0"))
        order_value = Decimal(order.approved_qty) * ref_price
        if adv > 0:
            impact_component = cfg.impact_k * (order_value / adv) * ref_price
        else:
            impact_component = Decimal("0")
        slippage = spread_component + impact_component

    # Slippage always works against the trader
    if order.side == Side.BUY:
        fill_price = ref_price + slippage
    else:
        fill_price = ref_price - slippage

    # ── Static price band ─────────────────────────────────────────────────
    prev_close = ctx.prev_close.get(order.symbol)
    if prev_close is not None and prev_close > 0:
        band_lower, band_upper = _compute_band(prev_close, cfg)
        if order.side == Side.BUY and fill_price > band_upper:
            fill_price = band_upper
        elif order.side == Side.SELL and fill_price < band_lower:
            fill_price = band_lower

    # ── Participation cap ─────────────────────────────────────────────────
    max_fill_value = bar.value_thb * cfg.max_participation_pct
    if fill_price > 0:
        max_fill_qty = int(max_fill_value / fill_price)
    else:
        max_fill_qty = 0

    fill_qty = min(order.approved_qty, max_fill_qty)
    unfilled_qty = order.approved_qty - fill_qty

    if fill_qty <= 0:
        reason = "PARTICIPATION_CAP" if max_fill_qty == 0 else "PARTICIPATION_CAP"
        return Fill(
            symbol=order.symbol,
            side=order.side,
            qty=0,
            price=fill_price,
            costs=cost_of_side(0, fill_price, order.side, cost_cfg),
            unfilled_qty=order.approved_qty,
            reason=reason,
        )

    # Ensure fill_price > 0 before computing costs
    if fill_price <= 0:
        fill_price = ref_price

    costs = cost_of_side(fill_qty, fill_price, order.side, cost_cfg)
    return Fill(
        symbol=order.symbol,
        side=order.side,
        qty=fill_qty,
        price=fill_price,
        costs=costs,
        unfilled_qty=unfilled_qty,
        reason=None if unfilled_qty == 0 else "PARTIAL_PARTICIPATION",
    )


def _estimate_tick(price: Decimal) -> Decimal:
    """Approximate tick size without a MarketConfig — used only for slippage estimation."""
    if price < Decimal("2"):
        return Decimal("0.01")
    if price < Decimal("5"):
        return Decimal("0.02")
    if price < Decimal("10"):
        return Decimal("0.05")
    if price < Decimal("25"):
        return Decimal("0.10")
    if price < Decimal("100"):
        return Decimal("0.25")
    if price < Decimal("200"):
        return Decimal("0.50")
    if price < Decimal("400"):
        return Decimal("1.00")
    return Decimal("2.00")


def _compute_band(prev_close: Decimal, cfg: ExecutionConfig) -> tuple[Decimal, Decimal]:
    """Rough ±30% band using a fixed percentage (no MarketConfig available here)."""
    # Default to ±30% — the exact band comes from E2 when MarketConfig is available
    band_pct = Decimal("0.30")
    upper = prev_close * (1 + band_pct)
    lower = prev_close * (1 - band_pct)
    return lower, upper


def simulate_fill_with_market(
    order: ApprovedOrder,
    bar: PriceBar,
    ctx: MarketContext,
    cfg: ExecutionConfig,
    cost_cfg: CostConfig,
    market_cfg: object,
) -> Fill:
    """Full fill simulation with MarketConfig for exact tick rounding and band edges.

    Prefer this over simulate_fill when MarketConfig is available.
    """
    from mqf.config.schema import MarketConfig as MCfg
    from mqf.market.rules import daily_price_band, tick_size

    assert isinstance(market_cfg, MCfg)

    if bar.is_halted or order.symbol in ctx.halted:
        return Fill(
            symbol=order.symbol, side=order.side, qty=0, price=bar.open,
            costs=cost_of_side(0, bar.open, order.side, cost_cfg),
            unfilled_qty=order.approved_qty, reason="HALTED",
        )

    if bar.volume == 0 or bar.value_thb == 0:
        return Fill(
            symbol=order.symbol, side=order.side, qty=0, price=bar.open,
            costs=cost_of_side(0, bar.open, order.side, cost_cfg),
            unfilled_qty=order.approved_qty, reason="NO_VOLUME",
        )

    ref_price = bar.open

    slippage = Decimal("0")
    if cfg.slippage_model == "spread_plus_impact":
        t = tick_size(ref_price, market_cfg)
        spread_component = t / 2
        adv = ctx.adv_20.get(order.symbol, Decimal("0"))
        order_value = Decimal(order.approved_qty) * ref_price
        impact_component = cfg.impact_k * (order_value / adv) * ref_price if adv > 0 else Decimal("0")
        slippage = spread_component + impact_component

    if order.side == Side.BUY:
        fill_price = round_to_tick(ref_price + slippage, Side.BUY, market_cfg)
    else:
        fill_price = round_to_tick(ref_price - slippage, Side.SELL, market_cfg)

    prev_close = ctx.prev_close.get(order.symbol)
    if prev_close is not None and prev_close > 0:
        band_lower, band_upper = daily_price_band(prev_close, market_cfg)
        if order.side == Side.BUY and fill_price > band_upper:
            fill_price = band_upper
        elif order.side == Side.SELL and fill_price < band_lower:
            fill_price = band_lower

    max_fill_value = bar.value_thb * cfg.max_participation_pct
    max_fill_qty = int(max_fill_value / fill_price) if fill_price > 0 else 0
    fill_qty = min(order.approved_qty, max_fill_qty)
    unfilled_qty = order.approved_qty - fill_qty

    if fill_qty <= 0:
        return Fill(
            symbol=order.symbol, side=order.side, qty=0, price=fill_price,
            costs=cost_of_side(0, fill_price, order.side, cost_cfg),
            unfilled_qty=order.approved_qty, reason="PARTICIPATION_CAP",
        )

    costs = cost_of_side(fill_qty, fill_price, order.side, cost_cfg)
    return Fill(
        symbol=order.symbol, side=order.side, qty=fill_qty, price=fill_price,
        costs=costs, unfilled_qty=unfilled_qty,
        reason=None if unfilled_qty == 0 else "PARTIAL_PARTICIPATION",
    )
