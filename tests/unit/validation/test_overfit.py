"""G2 acceptance criteria: deflated Sharpe, PBO/CSCV, minimum track record length, trial counter."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest

from mqf.validation._stats import effective_sample_size
from mqf.validation.overfit import (
    deflated_sharpe_ratio,
    minimum_track_record_length,
    probability_of_backtest_overfitting,
)
from mqf.validation.trials import TrialCounter


class TestDeflatedSharpeRatio:
    def test_single_trial_reduces_to_plain_significance_test(self) -> None:
        """n_trials=1, variance=0 -> no deflation benchmark -> SR0=0."""
        result = deflated_sharpe_ratio(
            observed_sharpe=0.15, n_trials=1, n_observations=252,
            skew=0.0, kurtosis=3.0, variance_of_trial_sharpes=0.0,
        )
        assert result.benchmark_sharpe_null == 0.0
        assert 0.0 <= result.deflated_sharpe <= 1.0

    def test_more_trials_lowers_deflated_sharpe_holding_everything_else_fixed(self) -> None:
        low = deflated_sharpe_ratio(
            observed_sharpe=0.1, n_trials=1, n_observations=252,
            skew=0.0, kurtosis=3.0, variance_of_trial_sharpes=0.01,
        )
        high = deflated_sharpe_ratio(
            observed_sharpe=0.1, n_trials=50, n_observations=252,
            skew=0.0, kurtosis=3.0, variance_of_trial_sharpes=0.01,
        )
        assert high.benchmark_sharpe_null > low.benchmark_sharpe_null
        assert high.deflated_sharpe < low.deflated_sharpe

    def test_regression_exact_value_for_fixed_inputs(self) -> None:
        """Pins the formula's output so a future refactor can't silently change it."""
        result = deflated_sharpe_ratio(
            observed_sharpe=0.1, n_trials=50, n_observations=252,
            skew=0.0, kurtosis=3.0, variance_of_trial_sharpes=0.01,
        )
        assert result.benchmark_sharpe_null == pytest.approx(0.22763, abs=1e-4)
        assert result.deflated_sharpe == pytest.approx(0.02185, abs=1e-4)

    def test_negative_skew_and_fat_tails_lower_deflated_sharpe(self) -> None:
        """With no multiple-testing benchmark to fight (n_trials=1, SR0=0), a positive
        observed Sharpe is easier to claim as significant against thin, normal tails
        than against fat, negatively-skewed ones."""
        normal = deflated_sharpe_ratio(
            observed_sharpe=0.1, n_trials=1, n_observations=252,
            skew=0.0, kurtosis=3.0, variance_of_trial_sharpes=0.0,
        )
        fat_tailed = deflated_sharpe_ratio(
            observed_sharpe=0.1, n_trials=1, n_observations=252,
            skew=-1.5, kurtosis=8.0, variance_of_trial_sharpes=0.0,
        )
        assert fat_tailed.deflated_sharpe < normal.deflated_sharpe


class TestMinimumTrackRecordLength:
    def test_reports_a_finite_length_for_a_positive_edge(self) -> None:
        mtrl = minimum_track_record_length(sharpe=0.05, skew=0.0, kurtosis=3.0, target=0.0)
        assert mtrl > 0
        assert math.isfinite(mtrl)

    def test_infinite_when_sharpe_does_not_exceed_target(self) -> None:
        at_target = minimum_track_record_length(sharpe=0.0, skew=0.0, kurtosis=3.0, target=0.0)
        below_target = minimum_track_record_length(sharpe=-0.1, skew=0.0, kurtosis=3.0, target=0.0)
        assert at_target == math.inf
        assert below_target == math.inf

    def test_higher_sharpe_needs_a_shorter_track_record(self) -> None:
        weak = minimum_track_record_length(sharpe=0.02, skew=0.0, kurtosis=3.0)
        strong = minimum_track_record_length(sharpe=0.2, skew=0.0, kurtosis=3.0)
        assert strong < weak


class TestProbabilityOfBacktestOverfitting:
    def test_overfit_input_exceeds_half(self) -> None:
        """Each config's mean return is anti-correlated between its two halves --
        the in-sample winner is close to guaranteed to be an out-of-sample loser."""
        rng = np.random.default_rng(0)
        t, n = 64, 8
        matrix = np.zeros((t, n))
        half = t // 2
        for j in range(n):
            first_half_mean = rng.uniform(-0.02, 0.02)
            matrix[:half, j] = rng.normal(first_half_mean, 0.001, half)
            matrix[half:, j] = rng.normal(-first_half_mean, 0.001, t - half)
        result = probability_of_backtest_overfitting(matrix, n_splits=16)
        assert result.pbo > 0.5
        assert result.overfit

    def test_genuine_signal_input_has_low_pbo(self) -> None:
        """One config is uniformly better everywhere -- no reason for it to lose out-of-sample."""
        rng = np.random.default_rng(1)
        t, n = 64, 8
        matrix = rng.normal(0.0, 0.01, size=(t, n))
        matrix[:, 0] += 0.01  # config 0 is genuinely, consistently better
        result = probability_of_backtest_overfitting(matrix, n_splits=16)
        assert result.pbo < 0.5

    def test_rejects_odd_n_splits(self) -> None:
        with pytest.raises(ValueError, match="even"):
            probability_of_backtest_overfitting(np.zeros((32, 4)), n_splits=15)

    def test_rejects_single_configuration(self) -> None:
        with pytest.raises(ValueError, match="2 configurations"):
            probability_of_backtest_overfitting(np.zeros((32, 1)), n_splits=16)


class TestEffectiveSampleSize:
    def test_independent_series_keeps_full_n(self) -> None:
        rng = np.random.default_rng(2)
        xs = list(rng.normal(0, 1, 500))
        n_eff = effective_sample_size(xs)
        assert n_eff == pytest.approx(500, rel=0.15)

    def test_highly_autocorrelated_series_shrinks_n(self) -> None:
        rng = np.random.default_rng(3)
        xs = [0.0]
        for _ in range(499):
            xs.append(0.95 * xs[-1] + rng.normal(0, 0.1))
        n_eff = effective_sample_size(xs)
        assert n_eff < 100


class TestTrialCounter:
    def test_persists_across_process_restarts(self, tmp_path: Path) -> None:
        store = tmp_path / "store.duckdb"
        c1 = TrialCounter(store)
        c1.record("mean_reversion", "hash1", "trial 1")
        c1.record("mean_reversion", "hash2", "trial 2")

        c2 = TrialCounter(store)  # simulates a fresh process
        assert c2.count("mean_reversion") == 2

    def test_aggregates_by_theme_not_spec_hash(self, tmp_path: Path) -> None:
        counter = TrialCounter(tmp_path / "store.duckdb")
        counter.record("mean_reversion", "hash_a", "variant a")
        counter.record("mean_reversion", "hash_b", "variant b")
        counter.record("foreign_flow", "hash_c", "unrelated theme")
        assert counter.count("mean_reversion") == 2
        assert counter.count("foreign_flow") == 1

    def test_record_returns_the_new_count(self, tmp_path: Path) -> None:
        counter = TrialCounter(tmp_path / "store.duckdb")
        assert counter.record("theme", "h1", "first") == 1
        assert counter.record("theme", "h2", "second") == 2

    def test_sharpe_variance_needs_at_least_two_values(self, tmp_path: Path) -> None:
        counter = TrialCounter(tmp_path / "store.duckdb")
        assert counter.sharpe_variance("theme") == 0.0
        counter.record("theme", "h1", "first", oos_sharpe=0.1)
        assert counter.sharpe_variance("theme") == 0.0
        counter.record("theme", "h2", "second", oos_sharpe=0.3)
        assert counter.sharpe_variance("theme") > 0.0
