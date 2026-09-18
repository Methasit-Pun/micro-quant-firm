"""Internal pure-math helpers shared across the validation gauntlet.

`mqf.validation` sits below `mqf.reporting` in the import-linter layer stack
(ARCHITECTURE.md layers: reporting > validation > backtest > ... ), so it
cannot import `mqf.reporting.metrics` — these are small, independent
re-implementations of the return-series statistics G1-G4 need, computed
directly off a nav curve. Not part of the public `mqf.validation` API;
`gate.py` re-derives the numbers it reports to the operator from here so the
gate's verdict never depends on a metric it cannot see the formula for.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

_NAN = float("nan")


def returns_from_nav(navs: Sequence[float]) -> list[float]:
    """Simple daily returns from a nav series. Empty/singleton input -> []."""
    if len(navs) < 2:
        return []
    return [navs[i] / navs[i - 1] - 1.0 for i in range(1, len(navs)) if navs[i - 1] != 0]


def mean(xs: Sequence[float]) -> float:
    return sum(xs) / len(xs) if xs else _NAN


def stdev(xs: Sequence[float], *, ddof: int = 1) -> float:
    n = len(xs)
    if n <= ddof:
        return _NAN
    m = mean(xs)
    return float((sum((x - m) ** 2 for x in xs) / (n - ddof)) ** 0.5)


def skewness(xs: Sequence[float]) -> float:
    n = len(xs)
    if n < 3:
        return _NAN
    m = mean(xs)
    s = stdev(xs, ddof=1)
    if not s or math.isnan(s) or s == 0:
        return _NAN
    m3 = sum((x - m) ** 3 for x in xs) / n
    return m3 / (s**3)


def excess_kurtosis(xs: Sequence[float]) -> float:
    n = len(xs)
    if n < 4:
        return _NAN
    m = mean(xs)
    s = stdev(xs, ddof=1)
    if not s or math.isnan(s) or s == 0:
        return _NAN
    m4 = sum((x - m) ** 4 for x in xs) / n
    return m4 / (s**4) - 3.0


def sharpe_ratio(
    returns: Sequence[float], *, risk_free_annual: float = 0.0, trading_days_per_year: int = 245
) -> float:
    """Annualised Sharpe on simple daily returns, excess over a flat daily risk-free rate."""
    if len(returns) < 2:
        return _NAN
    daily_rf = (1.0 + risk_free_annual) ** (1.0 / trading_days_per_year) - 1.0
    excess = [r - daily_rf for r in returns]
    s = stdev(excess, ddof=1)
    if not s or math.isnan(s) or s == 0:
        return _NAN
    return float((mean(excess) / s) * (trading_days_per_year**0.5))


def per_period_sharpe(
    returns: Sequence[float], *, risk_free_annual: float = 0.0, trading_days_per_year: int = 245
) -> float:
    """Sharpe on the native period of `returns`, without annualising -- what DSR/PSR expect."""
    if len(returns) < 2:
        return _NAN
    daily_rf = (1.0 + risk_free_annual) ** (1.0 / trading_days_per_year) - 1.0
    excess = [r - daily_rf for r in returns]
    s = stdev(excess, ddof=1)
    if not s or math.isnan(s) or s == 0:
        return _NAN
    return mean(excess) / s


def cagr(navs: Sequence[float], *, trading_days_per_year: int = 245) -> float:
    if len(navs) < 2 or navs[0] <= 0:
        return _NAN
    years = (len(navs) - 1) / trading_days_per_year
    if years <= 0:
        return _NAN
    ratio = navs[-1] / navs[0]
    if ratio < 0:
        return _NAN  # a negative NAV ratio has no real-valued fractional power
    return float(ratio ** (1.0 / years) - 1.0)


def total_return(navs: Sequence[float]) -> float:
    if len(navs) < 2 or navs[0] == 0:
        return _NAN
    return navs[-1] / navs[0] - 1.0


def max_drawdown(navs: Sequence[float]) -> float:
    """Most negative peak-to-trough drawdown, as a negative fraction (0.0 if none)."""
    if not navs:
        return _NAN
    peak = navs[0]
    worst = 0.0
    for nav in navs:
        peak = max(peak, nav)
        if peak > 0:
            worst = min(worst, (nav - peak) / peak)
    return worst


def autocorrelation(xs: Sequence[float], lag: int = 1) -> float:
    n = len(xs)
    if n <= lag + 1:
        return _NAN
    m = mean(xs)
    num = sum((xs[i] - m) * (xs[i - lag] - m) for i in range(lag, n))
    den = sum((x - m) ** 2 for x in xs)
    if den == 0:
        return _NAN
    return num / den


def effective_sample_size(xs: Sequence[float]) -> float:
    """N adjusted for lag-1 autocorrelation: N_eff = N * (1 - rho) / (1 + rho).

    For a market-level signal, symbol-days vastly overcount independent
    observations (G2 requirement 6) — this is the standard AR(1) correction
    (see e.g. Newey & West 1994 for the underlying idea of autocorrelation-
    adjusted variance). Falls back to raw N when autocorrelation cannot be
    estimated or would inflate rather than shrink the count.
    """
    n = len(xs)
    if n == 0:
        return 0.0
    rho = autocorrelation(xs, lag=1)
    if math.isnan(rho) or rho <= -1 or rho >= 1:
        return float(n)
    n_eff = n * (1 - rho) / (1 + rho)
    return max(1.0, min(float(n), n_eff))
