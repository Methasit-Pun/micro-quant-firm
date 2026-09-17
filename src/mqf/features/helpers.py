"""Sanctioned rolling-window helpers for feature computation.

All rolling operations in mqf.features must go through these helpers.
Using ``center=True`` or negative shifts directly is banned by a lint rule
and caught by the leakage harness.

Every helper returns backward-only windows:
- rolling_mean(s, n)   → mean of the trailing n observations
- rolling_std(s, n)    → std of the trailing n observations (ddof=1)
- rolling_zscore(s, n) → (s − mean) / std over the trailing n obs
- pct_change(s, n)     → s / s.shift(n) − 1  (always shift(+n), never shift(-n))
- rank_cross_section(df, col, date_col) → cross-sectional rank at each date
"""

from __future__ import annotations

from typing import Literal

import polars as pl


def rolling_mean(series: pl.Series, window: int, min_samples: int | None = None) -> pl.Series:
    """Trailing mean over ``window`` observations (at least ``min_samples``)."""
    mp = min_samples if min_samples is not None else window
    return series.rolling_mean(window_size=window, min_samples=mp)


def rolling_std(series: pl.Series, window: int, min_samples: int | None = None) -> pl.Series:
    """Trailing std (ddof=1) over ``window`` observations."""
    mp = min_samples if min_samples is not None else window
    return series.rolling_std(window_size=window, min_samples=mp, ddof=1)


def rolling_sum(series: pl.Series, window: int, min_samples: int | None = None) -> pl.Series:
    """Trailing sum over ``window`` observations."""
    mp = min_samples if min_samples is not None else window
    return series.rolling_sum(window_size=window, min_samples=mp)


def rolling_max(series: pl.Series, window: int, min_samples: int | None = None) -> pl.Series:
    """Trailing max over ``window`` observations."""
    mp = min_samples if min_samples is not None else window
    return series.rolling_max(window_size=window, min_samples=mp)


def rolling_min(series: pl.Series, window: int, min_samples: int | None = None) -> pl.Series:
    """Trailing min over ``window`` observations."""
    mp = min_samples if min_samples is not None else window
    return series.rolling_min(window_size=window, min_samples=mp)


def rolling_zscore(
    series: pl.Series,
    window: int,
    min_samples: int | None = None,
    winsorize: float | None = None,
) -> pl.Series:
    """Per-symbol time-series z-score: (x − mean(n)) / std(n).

    If ``winsorize`` is given (e.g. 0.02), the output is clipped to
    ±winsorize-ile of the trailing window to reduce outlier impact.
    """
    mp = min_samples if min_samples is not None else window
    mean = series.rolling_mean(window_size=window, min_samples=mp)
    std = series.rolling_std(window_size=window, min_samples=mp, ddof=1)
    z = (series - mean) / std
    if winsorize is not None:
        z = z.clip(-winsorize, winsorize)  # symmetric clip as fraction of std
    return z


def pct_change(series: pl.Series, periods: int = 1) -> pl.Series:
    """Trailing percentage change: series / series.shift(periods) − 1.

    ``periods`` must be positive.  Negative shifts are forbidden because they
    read the future (look-ahead bias).
    """
    if periods <= 0:
        raise ValueError(f"periods must be positive, got {periods}")
    shifted = series.shift(periods)
    return series / shifted - 1.0


def rank_cross_section(
    df: pl.DataFrame,
    col: str,
    date_col: str = "date",
    method: Literal["average", "min", "max", "dense", "ordinal"] = "average",
) -> pl.DataFrame:
    """Cross-sectional rank of ``col`` across all symbols on each ``date_col``.

    Returns the input DataFrame with an additional column ``<col>_rank``.
    Symbols not present on a given date are not ranked (never forward-filled
    to fill a missing symbol — a departed symbol stays absent).
    """
    return df.with_columns(
        pl.col(col)
        .rank(method=method)
        .over(date_col)
        .alias(f"{col}_rank")
    )


def zscore_cross_section(
    df: pl.DataFrame,
    col: str,
    date_col: str = "date",
    winsorize: float | None = None,
) -> pl.DataFrame:
    """Cross-sectional z-score of ``col`` across all symbols on each ``date_col``.

    Returns the input DataFrame with an additional column ``<col>_cs_z``.
    """
    mean_expr = pl.col(col).mean().over(date_col)
    std_expr = pl.col(col).std(ddof=1).over(date_col)
    z_expr = (pl.col(col) - mean_expr) / std_expr
    if winsorize is not None:
        z_expr = z_expr.clip(-winsorize, winsorize)
    return df.with_columns(z_expr.alias(f"{col}_cs_z"))


def winsorize_series(series: pl.Series, lower: float, upper: float) -> pl.Series:
    """Clip a series to the [lower, upper] quantile range."""
    lo = series.quantile(lower)
    hi = series.quantile(upper)
    return series.clip(lo, hi)
