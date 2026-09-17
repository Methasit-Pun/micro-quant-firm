"""Shared market-layer types: Side, PriceBar, MarketContext, TradeabilityResult."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import Enum


class Side(Enum):
    BUY = "BUY"
    SELL = "SELL"


@dataclass(frozen=True)
class PriceBar:
    """One day's OHLCV data for a symbol."""

    symbol: str
    date: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int        # shares traded
    value_thb: Decimal  # THB value traded (typically close * volume)
    is_halted: bool = False


@dataclass(frozen=True)
class TradeabilityResult:
    tradeable: bool
    reason: str | None = None  # None when tradeable; reason code when not


@dataclass(frozen=True)
class MarketContext:
    """All market state needed for a given simulation date."""

    trade_date: date
    prev_close: Mapping[str, Decimal]   # yesterday's close by symbol
    bars: Mapping[str, PriceBar]        # today's bar by symbol
    halted: frozenset[str]              # symbols halted on this date
    adv_20: Mapping[str, Decimal]       # 20-day average daily value (THB)
    sector: Mapping[str, str]           # point-in-time sector by symbol
    listed: frozenset[str]              # symbols actively listed on this date
    trading_days: frozenset[date] = field(default_factory=frozenset)  # calendar
