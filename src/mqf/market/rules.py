"""E2 — SET market rules: board lots, tick sizes, price bands, tradeability.

Shared verbatim by backtest and live execution (ARCHITECTURE.md D6) — one
implementation so the two can never disagree.
"""

from __future__ import annotations

from datetime import date
from decimal import ROUND_CEILING, Decimal

from mqf.config.schema import MarketConfig
from mqf.market.types import MarketContext, Side, TradeabilityResult

_CENT = Decimal("0.01")


def board_lot(symbol: str, price: Decimal, cfg: MarketConfig) -> int:  # noqa: ARG001
    """Return the board lot size for `symbol`. Checks per-symbol overrides first."""
    return cfg.symbol_lot_overrides.get(symbol, cfg.board_lot_size)


def lots_affordable(cash: Decimal, price: Decimal, symbol: str, cfg: MarketConfig) -> int:
    """Maximum whole lots purchasable with `cash` at `price`."""
    lot = board_lot(symbol, price, cfg)
    lot_cost = Decimal(lot) * price
    if lot_cost <= 0:
        return 0
    return int(cash // lot_cost)


def tick_size(price: Decimal, cfg: MarketConfig) -> Decimal:
    """Return the tick size for a price.

    The table maps price < below_thb → tick. The last row catches all prices
    >= its below_thb (the table is treated as open on the right).
    """
    for band in cfg.tick_table:
        if price < band.below_thb:
            return band.tick_thb
    return cfg.tick_table[-1].tick_thb


def round_to_tick(price: Decimal, side: Side, cfg: MarketConfig) -> Decimal:
    """Round price to a valid tick, never in the trader's favour.

    BUY: round down (trader gets worse price when buying).
    SELL: round up (trader gets worse price when selling).
    """
    t = tick_size(price, cfg)
    if side == Side.BUY:
        # floor to nearest tick
        return (price // t) * t
    else:
        # ceiling to nearest tick
        ticks = price / t
        if ticks == ticks.to_integral_value():
            return price
        return ticks.to_integral_value(rounding=ROUND_CEILING) * t


def is_valid_tick(price: Decimal, cfg: MarketConfig) -> bool:
    """Return True if ``price`` lies exactly on the tick grid for its price level."""
    t = tick_size(price, cfg)
    remainder = price % t
    return remainder == Decimal("0")


def daily_price_band(prev_close: Decimal, cfg: MarketConfig) -> tuple[Decimal, Decimal]:
    """Static ±price_band_pct band from prev_close, both edges tick-rounded.

    Lower edge rounds UP (so orders just inside band are valid).
    Upper edge rounds DOWN (so orders just inside band are valid).
    """
    raw_upper = prev_close * (1 + cfg.price_band_pct)
    raw_lower = prev_close * (1 - cfg.price_band_pct)
    # Upper: round down — orders at the ceiling must be valid ticks
    t_upper = tick_size(raw_upper, cfg)
    upper = (raw_upper // t_upper) * t_upper
    # Lower: round up — orders at the floor must be valid ticks
    t_lower = tick_size(raw_lower, cfg)
    lower_ticks = raw_lower / t_lower
    if lower_ticks == lower_ticks.to_integral_value():
        lower = raw_lower
    else:
        lower = lower_ticks.to_integral_value(rounding=ROUND_CEILING) * t_lower
    return lower, upper


def dynamic_band(last_price: Decimal, cfg: MarketConfig) -> tuple[Decimal, Decimal]:
    """Post-2023 ±dynamic_band_pct band from last traded price (approximation on daily bars)."""
    raw_upper = last_price * (1 + cfg.dynamic_band_pct)
    raw_lower = last_price * (1 - cfg.dynamic_band_pct)
    t_upper = tick_size(raw_upper, cfg)
    upper = (raw_upper // t_upper) * t_upper
    t_lower = tick_size(raw_lower, cfg)
    lower_ticks = raw_lower / t_lower
    if lower_ticks == lower_ticks.to_integral_value():
        lower = raw_lower
    else:
        lower = lower_ticks.to_integral_value(rounding=ROUND_CEILING) * t_lower
    return lower, upper


def is_dynamic_band_active(as_of: date, cfg: MarketConfig) -> bool:
    """The dynamic band did not exist before its effective date.

    Applying 2024 rules to 2018 backtests is a regime error (PRD C7).
    """
    return as_of >= cfg.dynamic_band_effective_date


def is_tradeable(symbol: str, d: date, ctx: MarketContext) -> TradeabilityResult:
    """Check whether a symbol can be traded on date `d`.

    Returns a reason code so the blotter records why an order did not happen.
    """
    if symbol in ctx.halted:
        return TradeabilityResult(tradeable=False, reason="HALTED")
    if symbol not in ctx.listed:
        return TradeabilityResult(tradeable=False, reason="NOT_LISTED")
    if ctx.trading_days and d not in ctx.trading_days:
        return TradeabilityResult(tradeable=False, reason="HOLIDAY")
    return TradeabilityResult(tradeable=True)
