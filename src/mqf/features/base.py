"""Feature protocol and Panel type alias.

All feature computation in mqf/ codes against this Protocol only.
Concrete feature classes live in price_volume.py, flow.py, etc.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any, Protocol, runtime_checkable

import polars as pl

# Panel: (date, symbol, <data columns>)
# Returned by AsOfReader.prices() and fed into Feature.compute().
Panel = pl.DataFrame


@runtime_checkable
class Feature(Protocol):
    """Declarative interface every registered feature must satisfy.

    A feature must:
    - declare its lookback so the engine can warm up correctly,
    - declare its dependencies so the engine can topologically sort computation,
    - compute only from data at or before ``as_of`` (tested by the leakage harness),
    - use only the sanctioned helpers in ``mqf.features.helpers`` for rolling windows.
    """

    name: str
    lookback_days: int
    dependencies: tuple[str, ...]
    params: Mapping[str, Any]
    market_feature: bool  # True means one value per date (not per symbol)

    def compute(self, panel: Panel, as_of: date) -> pl.DataFrame:
        """Compute this feature over a panel.

        Args:
            panel: Price/flow data from AsOfReader, already spanning the warm-up
                   window (start - lookback_days to end).
            as_of: The knowledge date; the output must not contain information
                   that would not have been available on this date.

        Returns:
            DataFrame with columns ``(symbol, date, <name>)`` for per-symbol
            features, or ``(date, <name>)`` for market-level features
            (``market_feature=True``).
        """
        ...
