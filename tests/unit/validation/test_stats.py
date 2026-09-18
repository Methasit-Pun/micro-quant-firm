"""Tests for `mqf.validation._stats` — the pure-math helpers behind every gate verdict.

These are independently re-derived from `mqf.reporting.metrics` (see module
docstring), so their correctness is not covered by reporting tests. Every
function is exercised on its normal path and its NaN/degenerate-input guards,
since gate.py trusts these values directly.
"""

from __future__ import annotations

import math

import pytest

from mqf.validation._stats import (
    autocorrelation,
    cagr,
    effective_sample_size,
    excess_kurtosis,
    max_drawdown,
    mean,
    per_period_sharpe,
    returns_from_nav,
    sharpe_ratio,
    skewness,
    stdev,
    total_return,
)

# ── returns_from_nav ────────────────────────────────────────────────────────

def test_returns_from_nav_computes_simple_returns():
    assert returns_from_nav([100.0, 110.0, 99.0]) == pytest.approx([0.10, -0.10])


def test_returns_from_nav_empty_for_empty_input():
    assert returns_from_nav([]) == []


def test_returns_from_nav_empty_for_singleton():
    assert returns_from_nav([100.0]) == []


def test_returns_from_nav_skips_zero_denominator():
    assert returns_from_nav([0.0, 100.0]) == []


# ── mean / stdev ─────────────────────────────────────────────────────────────

def test_mean_of_values():
    assert mean([1.0, 2.0, 3.0]) == pytest.approx(2.0)


def test_mean_of_empty_is_nan():
    assert math.isnan(mean([]))


def test_stdev_normal_case():
    assert stdev([1.0, 2.0, 3.0]) == pytest.approx(1.0)


def test_stdev_returns_nan_when_n_leq_ddof():
    assert math.isnan(stdev([5.0], ddof=1))


def test_stdev_zero_ddof_allows_single_value():
    assert stdev([5.0], ddof=0) == pytest.approx(0.0)


# ── skewness ─────────────────────────────────────────────────────────────────

def test_skewness_returns_nan_for_fewer_than_three_points():
    assert math.isnan(skewness([1.0, 2.0]))


def test_skewness_zero_for_symmetric_data():
    assert skewness([1.0, 2.0, 3.0]) == pytest.approx(0.0, abs=1e-9)


def test_skewness_returns_nan_when_stdev_is_zero():
    assert math.isnan(skewness([2.0, 2.0, 2.0]))


def test_skewness_positive_for_right_tailed_data():
    assert skewness([1.0, 1.0, 1.0, 10.0]) > 0


# ── excess_kurtosis ────────────────────────────────────────────────────────

def test_excess_kurtosis_returns_nan_for_fewer_than_four_points():
    assert math.isnan(excess_kurtosis([1.0, 2.0, 3.0]))


def test_excess_kurtosis_returns_nan_when_stdev_is_zero():
    assert math.isnan(excess_kurtosis([2.0, 2.0, 2.0, 2.0]))


def test_excess_kurtosis_computes_finite_value_for_varied_data():
    result = excess_kurtosis([1.0, 2.0, 3.0, 4.0, 100.0])
    assert not math.isnan(result)


# ── sharpe_ratio ─────────────────────────────────────────────────────────────

def test_sharpe_ratio_returns_nan_for_fewer_than_two_returns():
    assert math.isnan(sharpe_ratio([0.01]))


def test_sharpe_ratio_returns_nan_when_stdev_is_zero():
    assert math.isnan(sharpe_ratio([0.01, 0.01, 0.01]))


def test_sharpe_ratio_positive_for_consistently_positive_returns():
    result = sharpe_ratio([0.01, 0.02, 0.015, 0.005])
    assert result > 0


# ── per_period_sharpe ────────────────────────────────────────────────────────

def test_per_period_sharpe_returns_nan_for_fewer_than_two_returns():
    assert math.isnan(per_period_sharpe([0.01]))


def test_per_period_sharpe_returns_nan_when_stdev_is_zero():
    assert math.isnan(per_period_sharpe([0.0, 0.0, 0.0]))


def test_per_period_sharpe_is_unannualised_ratio():
    returns = [0.02, -0.01, 0.03, 0.0]
    expected = mean(returns) / stdev(returns)
    assert per_period_sharpe(returns) == pytest.approx(expected)


# ── cagr ─────────────────────────────────────────────────────────────────────

def test_cagr_returns_nan_for_fewer_than_two_navs():
    assert math.isnan(cagr([100.0]))


def test_cagr_returns_nan_when_first_nav_non_positive():
    assert math.isnan(cagr([0.0, 100.0]))


def test_cagr_returns_nan_when_years_is_negative():
    assert math.isnan(cagr([100.0, 110.0], trading_days_per_year=-1))


def test_cagr_returns_nan_for_negative_nav_ratio():
    assert math.isnan(cagr([100.0, -50.0]))


def test_cagr_doubling_over_one_year():
    navs = [100.0, 200.0]
    result = cagr(navs, trading_days_per_year=1)
    assert result == pytest.approx(1.0)


# ── total_return ─────────────────────────────────────────────────────────────

def test_total_return_returns_nan_for_fewer_than_two_navs():
    assert math.isnan(total_return([100.0]))


def test_total_return_returns_nan_when_start_is_zero():
    assert math.isnan(total_return([0.0, 100.0]))


def test_total_return_computes_fraction():
    assert total_return([100.0, 150.0]) == pytest.approx(0.5)


# ── max_drawdown ─────────────────────────────────────────────────────────────

def test_max_drawdown_returns_nan_for_empty_navs():
    assert math.isnan(max_drawdown([]))


def test_max_drawdown_zero_for_monotonic_increase():
    assert max_drawdown([100.0, 110.0, 120.0]) == pytest.approx(0.0)


def test_max_drawdown_computes_worst_peak_to_trough():
    assert max_drawdown([100.0, 120.0, 90.0, 130.0]) == pytest.approx((90.0 - 120.0) / 120.0)


def test_max_drawdown_ignores_non_positive_peak():
    assert max_drawdown([0.0, -5.0, 10.0]) == pytest.approx(0.0)


# ── autocorrelation ──────────────────────────────────────────────────────────

def test_autocorrelation_returns_nan_when_n_too_small():
    assert math.isnan(autocorrelation([1.0, 2.0], lag=1))


def test_autocorrelation_returns_nan_when_denominator_zero():
    assert math.isnan(autocorrelation([2.0, 2.0, 2.0, 2.0], lag=1))


def test_autocorrelation_positive_for_trending_series():
    xs = [1.0, 2.0, 3.0, 4.0, 5.0]
    assert autocorrelation(xs, lag=1) > 0


# ── effective_sample_size ────────────────────────────────────────────────────

def test_effective_sample_size_zero_for_empty():
    assert effective_sample_size([]) == 0.0


def test_effective_sample_size_falls_back_to_n_when_autocorrelation_nan():
    assert effective_sample_size([2.0, 2.0, 2.0, 2.0]) == 4.0


def test_effective_sample_size_shrinks_for_positively_autocorrelated_series():
    xs = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0]
    result = effective_sample_size(xs)
    assert result < len(xs)
    assert result >= 1.0


def test_effective_sample_size_capped_at_n():
    xs = [1.0, -1.0, 1.0, -1.0, 1.0, -1.0]
    result = effective_sample_size(xs)
    assert result <= len(xs)
