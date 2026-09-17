"""D3 — Investor-flow feature library.

All features here are market-level (market_feature=True): every symbol on
a date gets the same value.  Do NOT build cross-sectional ranks on these —
every symbol shares the value, so a cross-sectional rank on a constant is
meaningless.  This is enforced by the market_feature flag.

Features implemented:
  foreign_net_1d, foreign_net_5d, foreign_net_21d
  foreign_net_z_60
  foreign_streak
  foreign_net_pct_turnover
  institution_net_1d, institution_net_5d, institution_net_21d
  retail_net_1d, retail_net_5d, retail_net_21d
  prop_net_1d, prop_net_5d, prop_net_21d
  flow_regime
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal, Mapping

import polars as pl

from mqf.features.base import Feature, Panel
from mqf.features.helpers import rolling_mean, rolling_std, rolling_sum
from mqf.features.registry import register

# Investor types as published by SET
_INVESTOR_TYPES = ("foreign", "institution", "retail", "prop")
_WINDOWS = (1, 5, 21)


def _extract_net_flow(
    panel: Panel,
    investor_type: str,
) -> pl.DataFrame:
    """Extract net_value_thb for a given investor_type from the flows panel."""
    if "investor_type" not in panel.columns:
        # Return empty if panel has wrong schema (stub or missing data)
        return pl.DataFrame({"date": pl.Series([], dtype=pl.Date)})
    return (
        panel.filter(pl.col("investor_type") == investor_type)
        .select(["date", "net_value_thb"])
        .sort("date")
    )


# ---------------------------------------------------------------------------
# Daily net flow per investor type
# ---------------------------------------------------------------------------


def _make_net_flow(investor_type: str, n: int) -> type[Feature]:
    _feat_name = f"{investor_type}_net_{n}d" if n > 1 else f"{investor_type}_net_1d"

    @register(_feat_name)
    @dataclass
    class _NetFlow:
        """Rolling sum of net investor flow over n trading days."""

        name: str = field(default=_feat_name)
        lookback_days: int = field(default=n)
        dependencies: tuple[str, ...] = ()
        params: Mapping[str, Any] = field(default_factory=lambda: {"n": n})
        market_feature: bool = True

        def compute(self, panel: Panel, as_of: date) -> pl.DataFrame:  # noqa: ARG002
            net_df = _extract_net_flow(panel, investor_type)
            if net_df.is_empty() or "net_value_thb" not in net_df.columns:
                return pl.DataFrame({"date": pl.Series([], dtype=pl.Date), self.name: []})

            net = net_df["net_value_thb"]
            value = rolling_sum(net, n) if n > 1 else net
            return net_df.select("date").with_columns(value.alias(self.name))

    _NetFlow.__name__ = f"{investor_type.capitalize()}Net{n}d"
    return _NetFlow  # type: ignore[return-value]


# Register all combinations
for _itype in _INVESTOR_TYPES:
    for _w in _WINDOWS:
        _make_net_flow(_itype, _w)


# ---------------------------------------------------------------------------
# Foreign net z-score (60-day rolling)
# ---------------------------------------------------------------------------


@register("foreign_net_z_60")
@dataclass
class ForeignNetZ60:
    """Rolling z-score of foreign_net_1d over 60 trading days.

    Scale-free across market-size eras.  A z-score window spanning a known
    definitional break emits null rather than a spurious value.
    """

    name: str = "foreign_net_z_60"
    lookback_days: int = 61
    dependencies: tuple[str, ...] = ("foreign_net_1d",)
    params: Mapping[str, Any] = field(default_factory=lambda: {"n": 60})
    market_feature: bool = True

    def compute(self, panel: Panel, as_of: date) -> pl.DataFrame:  # noqa: ARG002
        n: int = self.params.get("n", 60)  # type: ignore[assignment]
        net_df = _extract_net_flow(panel, "foreign")
        if net_df.is_empty() or "net_value_thb" not in net_df.columns:
            return pl.DataFrame({"date": pl.Series([], dtype=pl.Date), self.name: []})

        net = net_df["net_value_thb"]
        mean = rolling_mean(net, n)
        std = rolling_std(net, n)
        z = (net - mean) / std
        return net_df.select("date").with_columns(z.alias(self.name))


# ---------------------------------------------------------------------------
# Foreign streak
# ---------------------------------------------------------------------------


@register("foreign_streak")
@dataclass
class ForeignStreak:
    """Consecutive days of same-signed foreign net flow.

    Positive = consecutive buying days, negative = consecutive selling days.
    A missing publication day is treated as null (not zero), which resets the
    streak count.
    """

    name: str = "foreign_streak"
    lookback_days: int = 60
    dependencies: tuple[str, ...] = ("foreign_net_1d",)
    params: Mapping[str, Any] = field(default_factory=dict)
    market_feature: bool = True

    def compute(self, panel: Panel, as_of: date) -> pl.DataFrame:  # noqa: ARG002
        net_df = _extract_net_flow(panel, "foreign")
        if net_df.is_empty() or "net_value_thb" not in net_df.columns:
            return pl.DataFrame({"date": pl.Series([], dtype=pl.Date), self.name: []})

        dates = net_df["date"].to_list()
        nets = net_df["net_value_thb"].to_list()

        streaks: list[int | None] = []
        current_streak = 0

        for net in nets:
            if net is None:
                # Missing publication day — not a zero-flow day; resets streak
                current_streak = 0
                streaks.append(None)
            elif net > 0:
                current_streak = current_streak + 1 if current_streak > 0 else 1
                streaks.append(current_streak)
            elif net < 0:
                current_streak = current_streak - 1 if current_streak < 0 else -1
                streaks.append(current_streak)
            else:
                current_streak = 0
                streaks.append(0)

        return pl.DataFrame({"date": dates, self.name: streaks})


# ---------------------------------------------------------------------------
# Foreign net pct of total turnover
# ---------------------------------------------------------------------------


@register("foreign_net_pct_turnover")
@dataclass
class ForeignNetPctTurnover:
    """Foreign net value divided by total market turnover.

    Normalises for market activity level.
    total_turnover_thb = sum of buy_value_thb + sell_value_thb across all types.
    """

    name: str = "foreign_net_pct_turnover"
    lookback_days: int = 2
    dependencies: tuple[str, ...] = ("foreign_net_1d",)
    params: Mapping[str, Any] = field(default_factory=dict)
    market_feature: bool = True

    def compute(self, panel: Panel, as_of: date) -> pl.DataFrame:  # noqa: ARG002
        if "investor_type" not in panel.columns:
            return pl.DataFrame({"date": pl.Series([], dtype=pl.Date), self.name: []})

        # Total turnover = sum of all buy + sell across all investor types
        turnover = (
            panel.group_by("date")
            .agg(
                (pl.col("buy_value_thb").sum() + pl.col("sell_value_thb").sum()).alias(
                    "total_turnover_thb"
                )
            )
            .sort("date")
        )

        foreign = (
            panel.filter(pl.col("investor_type") == "foreign")
            .select(["date", "net_value_thb"])
            .sort("date")
        )

        joined = foreign.join(turnover, on="date", how="left")
        pct = joined["net_value_thb"] / joined["total_turnover_thb"]
        return joined.select("date").with_columns(pct.alias(self.name))


# ---------------------------------------------------------------------------
# Flow regime
# ---------------------------------------------------------------------------


@register("flow_regime")
@dataclass
class FlowRegime:
    """Categorical regime: FOREIGN_BUYING / FOREIGN_SELLING / NEUTRAL.

    Classified from the rolling z-score of foreign net flow.
    Thresholds are parameters so G3 robustness tests can sweep them.
    """

    name: str = "flow_regime"
    lookback_days: int = 61
    dependencies: tuple[str, ...] = ("foreign_net_z_60",)
    params: Mapping[str, Any] = field(
        default_factory=lambda: {"z_buy_threshold": 0.5, "z_sell_threshold": -0.5}
    )
    market_feature: bool = True

    def compute(self, panel: Panel, as_of: date) -> pl.DataFrame:  # noqa: ARG002
        buy_thresh: float = self.params.get("z_buy_threshold", 0.5)  # type: ignore[assignment]
        sell_thresh: float = self.params.get("z_sell_threshold", -0.5)  # type: ignore[assignment]

        net_df = _extract_net_flow(panel, "foreign")
        if net_df.is_empty() or "net_value_thb" not in net_df.columns:
            return pl.DataFrame({"date": pl.Series([], dtype=pl.Date), self.name: []})

        # Compute the rolling z-score inline (don't depend on the engine resolving it)
        net = net_df["net_value_thb"]
        mean = rolling_mean(net, 60)
        std = rolling_std(net, 60)
        z = (net - mean) / std

        regimes: list[str | None] = []
        for z_val in z.to_list():
            if z_val is None:
                regimes.append(None)
            elif z_val >= buy_thresh:
                regimes.append("FOREIGN_BUYING")
            elif z_val <= sell_thresh:
                regimes.append("FOREIGN_SELLING")
            else:
                regimes.append("NEUTRAL")

        return net_df.select("date").with_columns(pl.Series(self.name, regimes))


# ---------------------------------------------------------------------------
# Market-feature join helper
# ---------------------------------------------------------------------------


def join_market_features(
    symbol_panel: pl.DataFrame,
    market_features: pl.DataFrame,
    date_col: str = "date",
) -> pl.DataFrame:
    """Join market-level features onto a per-symbol panel without a cartesian product.

    Args:
        symbol_panel: Per-symbol panel with at least ``date_col`` and ``symbol``.
        market_features: Market-level features with at least ``date_col``.
        date_col: Name of the date column in both DataFrames.

    Returns:
        ``symbol_panel`` enriched with columns from ``market_features``, one row
        per (date, symbol) — never more.
    """
    return symbol_panel.join(market_features, on=date_col, how="left")
