"""D2 — Price and volume feature library.

All features use the sanctioned helpers from mqf.features.helpers.
No raw .rolling(center=True), no shift(-n).

Features implemented:
  ret_1d, ret_5d, ret_21d, ret_63d, ret_252d
  mom_12_1
  rev_z_21
  zscore_price_60
  vol_21, vol_63
  atr_14
  adv_20, adv_60
  dist_from_high_252
  gap_open
  range_pct
  up_days_ratio_21
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Mapping

import polars as pl

from mqf.features.base import Feature, Panel
from mqf.features.helpers import (
    pct_change,
    rolling_max,
    rolling_mean,
    rolling_std,
    rolling_sum,
)
from mqf.features.registry import register


def _per_symbol(panel: Panel, func: Any) -> pl.DataFrame:
    """Apply ``func(group_df) -> pl.Series`` per symbol, return stacked result."""
    results = []
    for symbol, grp in panel.sort(["symbol", "date"]).group_by("symbol", maintain_order=True):
        col = func(grp)
        results.append(grp.select(["date", "symbol"]).with_columns(col))
    if not results:
        return pl.DataFrame()
    return pl.concat(results)


# ---------------------------------------------------------------------------
# Trailing returns
# ---------------------------------------------------------------------------


def _make_trailing_return(n: int) -> type[Feature]:
    _feat_name = f"ret_{n}d"

    @register(_feat_name)
    @dataclass
    class _TrailingReturn:
        name: str = field(default=_feat_name)
        lookback_days: int = field(default=n + 1)
        dependencies: tuple[str, ...] = ()
        params: Mapping[str, Any] = field(default_factory=dict)
        market_feature: bool = False

        def compute(self, panel: Panel, as_of: date) -> pl.DataFrame:  # noqa: ARG002
            """Trailing n-day total return using adjusted close."""
            rows = []
            for symbol, grp in panel.sort(["symbol", "date"]).group_by(
                "symbol", maintain_order=True
            ):
                closes = grp["close"]
                ret = pct_change(closes, n)
                rows.append(
                    grp.select(["date", "symbol"]).with_columns(ret.alias(self.name))
                )
            if not rows:
                return pl.DataFrame({"date": [], "symbol": [], self.name: []})
            return pl.concat(rows)

    _TrailingReturn.__name__ = f"TrailingReturn{n}d"
    return _TrailingReturn  # type: ignore[return-value]


_ret_1d = _make_trailing_return(1)
_ret_5d = _make_trailing_return(5)
_ret_21d = _make_trailing_return(21)
_ret_63d = _make_trailing_return(63)
_ret_252d = _make_trailing_return(252)


# ---------------------------------------------------------------------------
# Momentum 12-1 month (skip most recent month)
# ---------------------------------------------------------------------------


@register("mom_12_1")
@dataclass
class Momentum12m1m:
    """Return from t−252 to t−21 (12m momentum skipping the most recent month).

    The skip is deliberate and standard — including the last month
    conflates momentum with short-term reversal.
    """

    name: str = "mom_12_1"
    lookback_days: int = 253
    dependencies: tuple[str, ...] = ()
    params: Mapping[str, Any] = field(default_factory=dict)
    market_feature: bool = False

    def compute(self, panel: Panel, as_of: date) -> pl.DataFrame:  # noqa: ARG002
        rows = []
        for symbol, grp in panel.sort(["symbol", "date"]).group_by(
            "symbol", maintain_order=True
        ):
            closes = grp["close"]
            # price at t−252 and t−21
            lagged_252 = closes.shift(252)
            lagged_21 = closes.shift(21)
            ret = lagged_21 / lagged_252 - 1.0
            rows.append(grp.select(["date", "symbol"]).with_columns(ret.alias(self.name)))
        if not rows:
            return pl.DataFrame({"date": [], "symbol": [], self.name: []})
        return pl.concat(rows)


# ---------------------------------------------------------------------------
# Reversal z-score (cross-sectional)
# ---------------------------------------------------------------------------


@register("rev_z_21")
@dataclass
class ReversalZ21:
    """Cross-sectional z-score of 21-day return, sign-flipped.

    The core mean-reversion signal: a stock with an extreme negative
    21-day return relative to peers gets a positive score.

    Params:
        n (int): Return window in trading days.
        winsorize (float | None): Symmetric winsorisation of the z-score.
    """

    name: str = "rev_z_21"
    lookback_days: int = 22
    dependencies: tuple[str, ...] = ("ret_21d",)
    params: Mapping[str, Any] = field(default_factory=lambda: {"n": 21, "winsorize": None})
    market_feature: bool = False

    def compute(self, panel: Panel, as_of: date) -> pl.DataFrame:  # noqa: ARG002
        rows = []
        for symbol, grp in panel.sort(["symbol", "date"]).group_by(
            "symbol", maintain_order=True
        ):
            closes = grp["close"]
            n: int = self.params.get("n", 21)  # type: ignore[assignment]
            ret = pct_change(closes, n)
            rows.append(grp.select(["date", "symbol"]).with_columns(ret.alias("_ret")))
        if not rows:
            return pl.DataFrame({"date": [], "symbol": [], self.name: []})
        all_rets = pl.concat(rows)

        winsorize: float | None = self.params.get("winsorize")  # type: ignore[assignment]

        mean_expr = pl.col("_ret").mean().over("date")
        std_expr = pl.col("_ret").std(ddof=1).over("date")
        z_expr = (pl.col("_ret") - mean_expr) / std_expr
        if winsorize is not None:
            z_expr = z_expr.clip(-winsorize, winsorize)
        # sign-flip: negative return → positive score
        z_expr = -z_expr

        return all_rets.with_columns(z_expr.alias(self.name)).drop("_ret")


# ---------------------------------------------------------------------------
# Price time-series z-score
# ---------------------------------------------------------------------------


@register("zscore_price_60")
@dataclass
class ZscorePrice60:
    """Per-symbol z-score of price relative to its trailing rolling mean/std.

    (price − rolling_mean(n)) / rolling_std(n)
    """

    name: str = "zscore_price_60"
    lookback_days: int = 61
    dependencies: tuple[str, ...] = ()
    params: Mapping[str, Any] = field(default_factory=lambda: {"n": 60})
    market_feature: bool = False

    def compute(self, panel: Panel, as_of: date) -> pl.DataFrame:  # noqa: ARG002
        n: int = self.params.get("n", 60)  # type: ignore[assignment]
        rows = []
        for symbol, grp in panel.sort(["symbol", "date"]).group_by(
            "symbol", maintain_order=True
        ):
            closes = grp["close"]
            mean = rolling_mean(closes, n)
            std = rolling_std(closes, n)
            z = (closes - mean) / std
            rows.append(grp.select(["date", "symbol"]).with_columns(z.alias(self.name)))
        if not rows:
            return pl.DataFrame({"date": [], "symbol": [], self.name: []})
        return pl.concat(rows)


# ---------------------------------------------------------------------------
# Volatility
# ---------------------------------------------------------------------------


def _make_vol(n: int) -> type[Feature]:
    _feat_name = f"vol_{n}"

    @register(_feat_name)
    @dataclass
    class _Vol:
        """Annualised volatility of daily returns over n trading days."""

        name: str = field(default=_feat_name)
        lookback_days: int = field(default=n + 1)
        dependencies: tuple[str, ...] = ()
        params: Mapping[str, Any] = field(default_factory=lambda: {"n": n})
        market_feature: bool = False

        def compute(self, panel: Panel, as_of: date) -> pl.DataFrame:  # noqa: ARG002
            rows = []
            for symbol, grp in panel.sort(["symbol", "date"]).group_by(
                "symbol", maintain_order=True
            ):
                closes = grp["close"]
                daily_ret = pct_change(closes, 1)
                vol = rolling_std(daily_ret, n)
                # Annualise using SET trading days ≈ 245
                ann_vol = vol * (245.0 ** 0.5)
                rows.append(
                    grp.select(["date", "symbol"]).with_columns(ann_vol.alias(self.name))
                )
            if not rows:
                return pl.DataFrame({"date": [], "symbol": [], self.name: []})
            return pl.concat(rows)

    _Vol.__name__ = f"Vol{n}d"
    return _Vol  # type: ignore[return-value]


_vol_21 = _make_vol(21)
_vol_63 = _make_vol(63)


# ---------------------------------------------------------------------------
# ATR-14
# ---------------------------------------------------------------------------


@register("atr_14")
@dataclass
class ATR14:
    """Average True Range over 14 trading days.

    Uses adjusted prices so a split does not register as a volatility event.
    TR = max(high−low, |high−prev_close|, |low−prev_close|)
    """

    name: str = "atr_14"
    lookback_days: int = 15
    dependencies: tuple[str, ...] = ()
    params: Mapping[str, Any] = field(default_factory=lambda: {"n": 14})
    market_feature: bool = False

    def compute(self, panel: Panel, as_of: date) -> pl.DataFrame:  # noqa: ARG002
        n: int = self.params.get("n", 14)  # type: ignore[assignment]
        rows = []
        for symbol, grp in panel.sort(["symbol", "date"]).group_by(
            "symbol", maintain_order=True
        ):
            high = grp["high"]
            low = grp["low"]
            close = grp["close"]
            prev_close = close.shift(1)
            hl = high - low
            hpc = (high - prev_close).abs()
            lpc = (low - prev_close).abs()
            tr = pl.Series(
                "tr",
                [
                    max(a, b, c) if a is not None and b is not None and c is not None else None
                    for a, b, c in zip(hl.to_list(), hpc.to_list(), lpc.to_list())
                ],
            )
            atr = rolling_mean(tr, n)
            rows.append(grp.select(["date", "symbol"]).with_columns(atr.alias(self.name)))
        if not rows:
            return pl.DataFrame({"date": [], "symbol": [], self.name: []})
        return pl.concat(rows)


# ---------------------------------------------------------------------------
# ADV
# ---------------------------------------------------------------------------


def _make_adv(n: int) -> type[Feature]:
    _feat_name = f"adv_{n}"

    @register(_feat_name)
    @dataclass
    class _ADV:
        """Rolling mean of daily traded value in THB over n trading days.

        Uses value_thb from the source where available (not volume × close).
        """

        name: str = field(default=_feat_name)
        lookback_days: int = field(default=n)
        dependencies: tuple[str, ...] = ()
        params: Mapping[str, Any] = field(default_factory=lambda: {"n": n})
        market_feature: bool = False

        def compute(self, panel: Panel, as_of: date) -> pl.DataFrame:  # noqa: ARG002
            rows = []
            for symbol, grp in panel.sort(["symbol", "date"]).group_by(
                "symbol", maintain_order=True
            ):
                value = grp["value_thb"]
                adv = rolling_mean(value, n)
                rows.append(
                    grp.select(["date", "symbol"]).with_columns(adv.alias(self.name))
                )
            if not rows:
                return pl.DataFrame({"date": [], "symbol": [], self.name: []})
            return pl.concat(rows)

    _ADV.__name__ = f"ADV{n}d"
    return _ADV  # type: ignore[return-value]


_adv_20 = _make_adv(20)
_adv_60 = _make_adv(60)


# ---------------------------------------------------------------------------
# Distance from 252-day high
# ---------------------------------------------------------------------------


@register("dist_from_high_252")
@dataclass
class DistFromHigh252:
    """Price / trailing 252-day high − 1 (negative = drawdown from peak)."""

    name: str = "dist_from_high_252"
    lookback_days: int = 252
    dependencies: tuple[str, ...] = ()
    params: Mapping[str, Any] = field(default_factory=lambda: {"n": 252})
    market_feature: bool = False

    def compute(self, panel: Panel, as_of: date) -> pl.DataFrame:  # noqa: ARG002
        n: int = self.params.get("n", 252)  # type: ignore[assignment]
        rows = []
        for symbol, grp in panel.sort(["symbol", "date"]).group_by(
            "symbol", maintain_order=True
        ):
            close = grp["close"]
            high_n = rolling_max(close, n)
            dist = close / high_n - 1.0
            rows.append(grp.select(["date", "symbol"]).with_columns(dist.alias(self.name)))
        if not rows:
            return pl.DataFrame({"date": [], "symbol": [], self.name: []})
        return pl.concat(rows)


# ---------------------------------------------------------------------------
# Overnight gap
# ---------------------------------------------------------------------------


@register("gap_open")
@dataclass
class GapOpen:
    """Open / previous close − 1 (overnight reaction)."""

    name: str = "gap_open"
    lookback_days: int = 2
    dependencies: tuple[str, ...] = ()
    params: Mapping[str, Any] = field(default_factory=dict)
    market_feature: bool = False

    def compute(self, panel: Panel, as_of: date) -> pl.DataFrame:  # noqa: ARG002
        rows = []
        for symbol, grp in panel.sort(["symbol", "date"]).group_by(
            "symbol", maintain_order=True
        ):
            open_ = grp["open"]
            prev_close = grp["close"].shift(1)
            gap = open_ / prev_close - 1.0
            rows.append(grp.select(["date", "symbol"]).with_columns(gap.alias(self.name)))
        if not rows:
            return pl.DataFrame({"date": [], "symbol": [], self.name: []})
        return pl.concat(rows)


# ---------------------------------------------------------------------------
# Intraday range
# ---------------------------------------------------------------------------


@register("range_pct")
@dataclass
class RangePct:
    """(high − low) / close — intraday volatility proxy."""

    name: str = "range_pct"
    lookback_days: int = 2
    dependencies: tuple[str, ...] = ()
    params: Mapping[str, Any] = field(default_factory=dict)
    market_feature: bool = False

    def compute(self, panel: Panel, as_of: date) -> pl.DataFrame:  # noqa: ARG002
        rows = []
        for symbol, grp in panel.sort(["symbol", "date"]).group_by(
            "symbol", maintain_order=True
        ):
            rng = (grp["high"] - grp["low"]) / grp["close"]
            rows.append(grp.select(["date", "symbol"]).with_columns(rng.alias(self.name)))
        if not rows:
            return pl.DataFrame({"date": [], "symbol": [], self.name: []})
        return pl.concat(rows)


# ---------------------------------------------------------------------------
# Up-days ratio
# ---------------------------------------------------------------------------


@register("up_days_ratio_21")
@dataclass
class UpDaysRatio21:
    """Fraction of positive return days in the trailing n-day window."""

    name: str = "up_days_ratio_21"
    lookback_days: int = 22
    dependencies: tuple[str, ...] = ()
    params: Mapping[str, Any] = field(default_factory=lambda: {"n": 21})
    market_feature: bool = False

    def compute(self, panel: Panel, as_of: date) -> pl.DataFrame:  # noqa: ARG002
        n: int = self.params.get("n", 21)  # type: ignore[assignment]
        rows = []
        for symbol, grp in panel.sort(["symbol", "date"]).group_by(
            "symbol", maintain_order=True
        ):
            daily_ret = pct_change(grp["close"], 1)
            up = (daily_ret > 0).cast(pl.Float64)
            ratio = rolling_mean(up, n)
            rows.append(grp.select(["date", "symbol"]).with_columns(ratio.alias(self.name)))
        if not rows:
            return pl.DataFrame({"date": [], "symbol": [], self.name: []})
        return pl.concat(rows)
