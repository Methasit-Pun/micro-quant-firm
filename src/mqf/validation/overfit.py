"""G2 -- deflated Sharpe ratio, probability of backtest overfitting, min track record length.

See docs/tasks/G2-overfit-statistics.md. All statistics here are computed on
the stitched out-of-sample curve from `mqf.validation.runner`, never on
in-sample results (requirement 7).

Sources:
    Bailey, D.H. and Lopez de Prado, M. (2014), "The Deflated Sharpe Ratio:
    Correcting for Selection Bias, Backtest Overfitting, and Non-Normality",
    Journal of Portfolio Management 40(5).
    Bailey, D.H., Borwein, J., Lopez de Prado, M. and Zhu, Q.J. (2015),
    "The Probability of Backtest Overfitting", Journal of Computational
    Finance. (Combinatorially Symmetric Cross-Validation, "CSCV".)
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass
from typing import cast

import numpy as np

_EULER_MASCHERONI = 0.5772156649015329


@dataclass(frozen=True)
class DSRResult:
    """Deflated Sharpe ratio result.

    `deflated_sharpe` is itself a probability in [0, 1]: the probability that
    the strategy's true Sharpe ratio exceeds `benchmark_sharpe_null` (the
    expected maximum Sharpe achievable by chance alone, given `n_trials`
    independent attempts). It is NOT the same number as `observed_sharpe`.
    """

    observed_sharpe: float
    deflated_sharpe: float
    benchmark_sharpe_null: float
    n_trials: int
    n_observations: int

    def exceeds_zero_at(self, confidence: float) -> bool:
        return self.deflated_sharpe >= confidence


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _inv_norm_cdf(p: float) -> float:
    """Inverse standard normal CDF (Acklam's rational approximation, |err| < 1.15e-9)."""
    if p <= 0.0:
        return -math.inf
    if p >= 1.0:
        return math.inf

    a = [
        -3.969683028665376e01, 2.209460984245205e02, -2.759285104469687e02,
        1.383577518672690e02, -3.066479806614716e01, 2.506628277459239e00,
    ]
    b = [
        -5.447609879822406e01, 1.615858368580409e02, -1.556989798598866e02,
        6.680131188771972e01, -1.328068155288572e01,
    ]
    c = [
        -7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e00,
        -2.549732539343734e00, 4.374664141464968e00, 2.938163982698783e00,
    ]
    d = [
        7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e00,
        3.754408661907416e00,
    ]

    p_low, p_high = 0.02425, 1 - 0.02425
    if p < p_low:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1
        )
    if p <= p_high:
        q = p - 0.5
        r = q * q
        return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / (
            ((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1
        )
    q = math.sqrt(-2 * math.log(1 - p))
    return -(
        ((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]
    ) / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1)


def _expected_max_sharpe_under_null(n_trials: int, variance_of_trial_sharpes: float) -> float:
    """SR_0: expected maximum Sharpe across `n_trials` independent zero-skill trials.

    Bailey & Lopez de Prado (2014) eq. 10. Falls back to 0.0 for n_trials <= 1
    (a single trial has no multiple-testing benchmark to deflate against).
    """
    if n_trials <= 1 or variance_of_trial_sharpes <= 0:
        return 0.0
    n = float(n_trials)
    z1 = _inv_norm_cdf(1.0 - 1.0 / n)
    z2 = _inv_norm_cdf(1.0 - 1.0 / (n * math.e))
    return math.sqrt(variance_of_trial_sharpes) * (
        (1 - _EULER_MASCHERONI) * z1 + _EULER_MASCHERONI * z2
    )


def _probabilistic_sharpe_ratio(
    observed_sharpe: float,
    benchmark_sharpe: float,
    n_observations: int,
    skew: float,
    kurtosis: float,
) -> float:
    """PSR(SR*): P(true Sharpe > SR*), per Bailey & Lopez de Prado (2012).

    `skew`/`kurtosis` are of the per-period return series (kurtosis here is
    the *non-excess* convention, i.e. 3.0 for a normal distribution) and
    `observed_sharpe` is the per-period (not annualised) Sharpe, consistent
    with `n_observations` counting the same periods.
    """
    if n_observations < 2:
        return float("nan")
    denom = 1.0 - skew * observed_sharpe + ((kurtosis - 1.0) / 4.0) * observed_sharpe**2
    if denom <= 0:
        # Degenerate non-normality; the ratio isn't well-defined -- treat as
        # maximal uncertainty rather than raising, since a gate check must
        # still be able to render a verdict.
        return 0.5
    z = (observed_sharpe - benchmark_sharpe) * math.sqrt(n_observations - 1) / math.sqrt(denom)
    return _norm_cdf(z)


def deflated_sharpe_ratio(
    observed_sharpe: float,
    n_trials: int,
    n_observations: int,
    skew: float,
    kurtosis: float,
    variance_of_trial_sharpes: float,
) -> DSRResult:
    """Deflated Sharpe ratio: PSR evaluated against the expected-max-Sharpe-by-chance benchmark.

    Args:
        observed_sharpe: the candidate's per-period Sharpe ratio.
        n_trials: trials attempted on this research theme (see `trials.py`).
        n_observations: number of return periods (use effective_sample_size
            for a market-level/autocorrelated signal, not the raw row count).
        skew: of the per-period return series.
        kurtosis: of the per-period return series, non-excess convention
            (add 3.0 to an "excess kurtosis" figure).
        variance_of_trial_sharpes: variance of the Sharpe ratios achieved
            across the `n_trials` attempts on this theme.
    """
    benchmark = _expected_max_sharpe_under_null(n_trials, variance_of_trial_sharpes)
    psr = _probabilistic_sharpe_ratio(
        observed_sharpe, benchmark, n_observations, skew, kurtosis
    )
    return DSRResult(
        observed_sharpe=observed_sharpe,
        deflated_sharpe=psr,
        benchmark_sharpe_null=benchmark,
        n_trials=n_trials,
        n_observations=n_observations,
    )


def minimum_track_record_length(
    sharpe: float, skew: float, kurtosis: float, target: float = 0.0, confidence: float = 0.95
) -> float:
    """Number of observations needed before `sharpe` is distinguishable from `target`.

    Bailey & Lopez de Prado (2012) eq. 16, inverted for `n`. Returns
    `math.inf` if `sharpe <= target` (never distinguishable in the direction
    that matters). `sharpe`/`target` are per-period, matching `skew`/`kurtosis`.
    """
    if sharpe <= target:
        return math.inf
    z = _inv_norm_cdf(confidence)
    denom = (sharpe - target) ** 2
    numerator = 1.0 - skew * sharpe + ((kurtosis - 1.0) / 4.0) * sharpe**2
    if numerator <= 0:
        numerator = 1.0
    return 1.0 + numerator * (z**2) / denom


@dataclass(frozen=True)
class PBOResult:
    """Probability of backtest overfitting via combinatorially symmetric cross-validation."""

    pbo: float
    n_combinations: int
    logits: tuple[float, ...]

    @property
    def overfit(self) -> bool:
        return self.pbo > 0.5


def _rank_avg(values: np.ndarray) -> np.ndarray:
    """Average ranks (1-based), ties get the mean rank -- no scipy dependency."""
    order = np.argsort(values, kind="mergesort")
    ranks = np.empty_like(order, dtype=float)
    sorted_vals = values[order]
    i = 0
    n = len(values)
    while i < n:
        j = i
        while j + 1 < n and sorted_vals[j + 1] == sorted_vals[i]:
            j += 1
        avg_rank = (i + j) / 2.0 + 1.0
        ranks[order[i : j + 1]] = avg_rank
        i = j + 1
    return ranks


def _column_sharpe(data: np.ndarray) -> np.ndarray:
    """Per-column, per-period Sharpe ratio (mean / std); 0 where std is 0."""
    mean = data.mean(axis=0)
    std = data.std(axis=0, ddof=1)
    return cast(np.ndarray, np.divide(mean, std, out=np.zeros_like(mean), where=std > 0))


def probability_of_backtest_overfitting(
    performance_matrix: np.ndarray, n_splits: int = 16
) -> PBOResult:
    """CSCV: fraction of splits where the in-sample-best configuration underperforms the OOS median.

    Args:
        performance_matrix: shape (T, N) -- T time periods (rows) x N candidate
            parameter configurations (columns), each cell a per-period return.
        n_splits: number of contiguous blocks to partition T into; must be
            even. The algorithm enumerates all C(n_splits, n_splits/2) ways
            to assign blocks to the training half (the complement is test).

    Raises:
        ValueError: if n_splits is odd, T can't be split into n_splits
            blocks, or N < 2 (nothing to select between).
    """
    if n_splits % 2 != 0:
        raise ValueError(f"n_splits must be even, got {n_splits}")
    t, n = performance_matrix.shape
    if n < 2:
        raise ValueError("performance_matrix needs at least 2 configurations to compare")
    if t < n_splits:
        raise ValueError(f"performance_matrix has only {t} rows, need >= n_splits={n_splits}")

    blocks = np.array_split(performance_matrix, n_splits, axis=0)
    half = n_splits // 2
    logits: list[float] = []

    for train_idx in itertools.combinations(range(n_splits), half):
        test_idx = tuple(i for i in range(n_splits) if i not in train_idx)
        train_data = np.concatenate([blocks[i] for i in train_idx], axis=0)
        test_data = np.concatenate([blocks[i] for i in test_idx], axis=0)

        train_stat = _column_sharpe(train_data)
        test_stat = _column_sharpe(test_data)

        best_idx = int(np.argmax(train_stat))
        ranks = _rank_avg(test_stat)
        omega = ranks[best_idx] / (n + 1.0)
        omega = min(max(omega, 1e-9), 1 - 1e-9)
        logits.append(math.log(omega / (1 - omega)))

    n_combos = len(logits)
    pbo = sum(1 for lam in logits if lam <= 0) / n_combos
    return PBOResult(pbo=pbo, n_combinations=n_combos, logits=tuple(logits))


def effective_sample_size(returns: list[float]) -> float:
    """Autocorrelation-adjusted N for a return series (G2 requirement 6). See `_stats.py`."""
    from mqf.validation._stats import effective_sample_size as _ess

    return _ess(returns)
