"""E1 — SET retail cash-account cost model.

All arithmetic is in Decimal with ROUND_HALF_UP at each rounding step, matching
Thai broker convention. No float anywhere in this module.
"""

from __future__ import annotations

import warnings
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from mqf.config.schema import CostConfig
from mqf.market.types import Side

_CENT = Decimal("0.01")
_STALE_DAYS = 180

_clock: Callable[[], date] = date.today
"""Patchable clock for staleness checks — tests monkeypatch this instead of
freezing wall-clock time, so a fixed `verified_on` fixture doesn't drift into
a spurious warning as real time passes."""


def _r(value: Decimal) -> Decimal:
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)


def _warn_if_stale(cfg: CostConfig) -> None:
    delta = (_clock() - cfg.verified_on).days
    if delta > _STALE_DAYS:
        warnings.warn(
            f"CostConfig.verified_on is {cfg.verified_on} ({delta} days ago); "
            "cost rates may be out of date — verify against current broker schedule",
            stacklevel=3,
        )


def _commission_rate_for(gross: Decimal, cfg: CostConfig) -> Decimal:
    if not cfg.commission_tiers:
        return cfg.commission_rate
    for tier in cfg.commission_tiers:
        if tier.max_notional_thb is None or gross < tier.max_notional_thb:
            return tier.rate
    return cfg.commission_tiers[-1].rate


@dataclass(frozen=True)
class CostBreakdown:
    gross: Decimal
    commission: Decimal
    commission_is_minimum: bool
    trading_fee: Decimal
    clearing_fee: Decimal
    regulatory_fee: Decimal
    vat: Decimal
    total_cost: Decimal
    net_cash_flow: Decimal   # negative for BUY, positive for SELL
    cost_bps: Decimal


def _build_breakdown(
    gross: Decimal,
    commission: Decimal,
    commission_is_minimum: bool,
    trading_fee: Decimal,
    clearing_fee: Decimal,
    regulatory_fee: Decimal,
    vat_rate: Decimal,
    vat_applies_to: tuple[str, ...],
    side: Side,
) -> CostBreakdown:
    component_map = {
        "commission": commission,
        "trading_fee": trading_fee,
        "clearing_fee": clearing_fee,
        "regulatory_fee": regulatory_fee,
    }
    vat_base = sum(
        (component_map[k] for k in vat_applies_to if k in component_map),
        Decimal("0"),
    )
    vat = _r(vat_base * vat_rate)
    total_cost = commission + trading_fee + clearing_fee + regulatory_fee + vat
    if side == Side.BUY:
        net_cash_flow = -(gross + total_cost)
    else:
        net_cash_flow = gross - total_cost
    cost_bps = _r(total_cost / gross * Decimal("10000")) if gross else Decimal("0")
    return CostBreakdown(
        gross=gross,
        commission=commission,
        commission_is_minimum=commission_is_minimum,
        trading_fee=trading_fee,
        clearing_fee=clearing_fee,
        regulatory_fee=regulatory_fee,
        vat=vat,
        total_cost=total_cost,
        net_cash_flow=net_cash_flow,
        cost_bps=cost_bps,
    )


def cost_of_side(qty: int, price: Decimal, side: Side, cfg: CostConfig) -> CostBreakdown:
    """Cost for a single order side.

    Uses the per_trade minimum when ``cfg.min_commission_basis == 'per_trade'``.
    """
    _warn_if_stale(cfg)
    gross = Decimal(qty) * price
    rate = _commission_rate_for(gross, cfg)
    raw_commission = _r(gross * rate)
    if cfg.min_commission_basis == "per_trade":
        commission_is_minimum = raw_commission < cfg.commission_min_thb
        commission = max(raw_commission, cfg.commission_min_thb)
    else:
        # per_day: caller (cost_of_day) handles the minimum; we return raw here
        commission_is_minimum = False
        commission = raw_commission
    trading_fee = _r(gross * cfg.trading_fee_rate)
    clearing_fee = _r(gross * cfg.clearing_fee_rate)
    regulatory_fee = _r(gross * cfg.regulatory_fee_rate)
    return _build_breakdown(
        gross, commission, commission_is_minimum,
        trading_fee, clearing_fee, regulatory_fee,
        cfg.vat_rate, cfg.vat_applies_to, side,
    )


def cost_of_day(
    orders: Sequence[tuple[int, Decimal, Side]],
    cfg: CostConfig,
) -> list[CostBreakdown]:
    """Compute costs for multiple orders on the same day, applying per_day minimum if configured.

    Each element of `orders` is (qty, price, side).
    For per_trade basis this is equivalent to calling cost_of_side for each order.
    For per_day basis the commission minimum applies once across all orders combined.
    """
    _warn_if_stale(cfg)
    if not orders:
        return []

    if cfg.min_commission_basis == "per_trade":
        return [cost_of_side(qty, price, side, cfg) for qty, price, side in orders]

    # per_day: compute raw commissions, then redistribute minimum pro-rata by gross
    grosses = [Decimal(qty) * price for qty, price, _ in orders]
    rates = [_commission_rate_for(g, cfg) for g in grosses]
    raw_commissions = [_r(g * r) for g, r in zip(grosses, rates, strict=True)]
    total_raw = sum(raw_commissions, Decimal("0"))

    if total_raw >= cfg.commission_min_thb:
        # minimum not binding
        breakdowns = []
        for (_qty, _price, side), g, raw_c in zip(
            orders, grosses, raw_commissions, strict=True
        ):
            tf = _r(g * cfg.trading_fee_rate)
            cf = _r(g * cfg.clearing_fee_rate)
            rf = _r(g * cfg.regulatory_fee_rate)
            breakdowns.append(
                _build_breakdown(
                    g, raw_c, False, tf, cf, rf, cfg.vat_rate, cfg.vat_applies_to, side
                )
            )
        return breakdowns

    # minimum applies: redistribute pro-rata by order gross
    total_gross = sum(grosses, Decimal("0"))
    breakdowns = []
    allocated = Decimal("0")
    for i, ((_qty, _price, side), g) in enumerate(zip(orders, grosses, strict=True)):
        if i < len(orders) - 1:
            share = _r(cfg.commission_min_thb * g / total_gross) if total_gross else Decimal("0")
        else:
            share = cfg.commission_min_thb - allocated  # last order gets the remainder
        allocated += share
        tf = _r(g * cfg.trading_fee_rate)
        cf = _r(g * cfg.clearing_fee_rate)
        rf = _r(g * cfg.regulatory_fee_rate)
        breakdowns.append(
            _build_breakdown(g, share, True, tf, cf, rf, cfg.vat_rate, cfg.vat_applies_to, side)
        )
    return breakdowns


def round_trip_cost_bps(price: Decimal, qty: int, cfg: CostConfig) -> Decimal:
    """Buy + sell cost of a round trip, in basis points of gross notional."""
    buy = cost_of_side(qty, price, Side.BUY, cfg)
    sell = cost_of_side(qty, price, Side.SELL, cfg)
    gross = Decimal(qty) * price
    return _r((buy.total_cost + sell.total_cost) / gross * Decimal("10000"))


def breakeven_move_pct(price: Decimal, qty: int, cfg: CostConfig) -> Decimal:
    """The percentage move required to cover a full round trip cost."""
    buy = cost_of_side(qty, price, Side.BUY, cfg)
    sell = cost_of_side(qty, price, Side.SELL, cfg)
    gross = Decimal(qty) * price
    return _r((buy.total_cost + sell.total_cost) / gross * Decimal("100"))


def min_economic_notional(cfg: CostConfig, max_cost_bps: Decimal) -> Decimal:
    """Minimum notional at which a round trip stays within `max_cost_bps`.

    Below this notional the minimum commission makes the trade uneconomic.
    """
    # At minimum commission on both sides:
    # round_trip_cost = 2 * commission_min + 2*(tf+cf+rf)*notional + vat
    # Solve: round_trip_cost / notional <= max_cost_bps / 10000
    # Approximation: ignores vat on commission for simplicity (conservative enough).
    other_rate = cfg.trading_fee_rate + cfg.clearing_fee_rate + cfg.regulatory_fee_rate
    # 2 * min + 2 * other_rate * N <= (max_cost_bps / 10000) * N
    # 2 * min <= N * ((max_cost_bps/10000) - 2*other_rate)
    effective_rate = max_cost_bps / Decimal("10000") - 2 * other_rate
    if effective_rate <= 0:
        return Decimal("Infinity")
    return _r(2 * cfg.commission_min_thb / effective_rate)
