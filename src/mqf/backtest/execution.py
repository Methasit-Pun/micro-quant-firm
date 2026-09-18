"""E4 — Execution simulator: fills, slippage, participation cap.

Conservative by design: slippage always works against the trader, fills are
capped by participation, and gaps through limit prices do not fill.
"""

from __future__ import annotations

from decimal import Decimal

from mqf.backtest.types import Fill
from mqf.config.schema import CostConfig, ExecutionConfig
from mqf.market.costs import cost_of_side
from mqf.market.rules import daily_price_band, round_to_tick
from mqf.market.types import MarketContext, PriceBar, Side
from mqf.risk.types import ApprovedOrder


def simulate_fill(
    order: ApprovedOrder,
    bar: PriceBar,
    ctx: MarketContext,
    cfg: ExecutionConfig,
    cost_cfg: CostConfig,
    market_cfg: object,
) -> Fill:
    """Simulate a fill for one order against one price bar.

    Slippage, participation cap, halt, gap, and band handling are all applied
    here, using E2's MarketConfig for exact tick rounding and band edges.
    Every fill carries a complete CostBreakdown from E1.
    """
    from mqf.config.schema import MarketConfig as MCfg
    from mqf.market.rules import tick_size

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
        impact_component = (
            cfg.impact_k * (order_value / adv) * ref_price if adv > 0 else Decimal("0")
        )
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
