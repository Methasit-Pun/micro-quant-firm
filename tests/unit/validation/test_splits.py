"""G1 acceptance criteria: simple_split, walk_forward, anchored_walk_forward, holdout, embargo."""

from __future__ import annotations

from datetime import date

import pytest

import mqf.features  # noqa: F401 - populate the feature registry
from mqf.backtest.types import DateWindow
from mqf.strategy.spec import StrategySpec
from mqf.validation.splits import (
    anchored_walk_forward,
    compute_min_embargo_days,
    simple_split,
    split_holdout,
    validate_embargo,
    walk_forward,
)


def _spec_with_feature(name: str) -> StrategySpec:
    return StrategySpec.model_validate({
        "id": "embargo_test",
        "hypothesis": "Fixture spec used only to exercise embargo/lookback computation logic.",
        "version": 1,
        "universe": "test",
        "features": [{"name": name}],
        "signal": {"expression": name, "filters": []},
        "entry": {"rank": "top_n", "n": 1},
        "exit": {"rules": [{"holding_days_gte": 1}]},
        "rebalance": {"frequency": "daily", "day": None, "execution": "next_open"},
        "sizing": {"method": "equal_weight", "target_positions": 1},
        "params": {},
        "param_grid": {},
    })


class TestSimpleSplit:
    def test_nonoverlapping_with_embargo_gap(self) -> None:
        window = DateWindow(start=date(2020, 1, 1), end=date(2020, 12, 31))
        split = simple_split(window, test_fraction=0.2, embargo_days=21)
        assert split.train.end < split.test.start
        gap = (split.test.start - split.train.end).days
        assert gap == 21
        assert split.train.start == window.start
        assert split.test.end == window.end

    def test_rejects_invalid_test_fraction(self) -> None:
        window = DateWindow(start=date(2020, 1, 1), end=date(2020, 12, 31))
        with pytest.raises(ValueError, match="test_fraction"):
            simple_split(window, test_fraction=1.5, embargo_days=21)

    def test_rejects_embargo_too_large_for_window(self) -> None:
        window = DateWindow(start=date(2020, 1, 1), end=date(2020, 1, 10))
        with pytest.raises(ValueError):
            simple_split(window, test_fraction=0.5, embargo_days=365)


class TestWalkForward:
    def test_tiles_with_no_overlap_between_test_segments(self) -> None:
        window = DateWindow(start=date(2015, 1, 1), end=date(2020, 1, 1))
        splits = walk_forward(window, 12, 3, 3, 21)
        assert len(splits) >= 3
        for a, b in zip(splits, splits[1:], strict=False):
            assert a.test.end <= b.test.start

    def test_each_split_has_the_embargo_gap(self) -> None:
        window = DateWindow(start=date(2015, 1, 1), end=date(2018, 1, 1))
        splits = walk_forward(window, 12, 3, 3, 21)
        for s in splits:
            assert (s.test.start - s.train.end).days == 21

    def test_no_splits_beyond_window_end(self) -> None:
        window = DateWindow(start=date(2015, 1, 1), end=date(2016, 6, 1))
        splits = walk_forward(window, 12, 3, 3, 21)
        for s in splits:
            assert s.test.end <= window.end

    def test_deterministic_across_calls(self) -> None:
        window = DateWindow(start=date(2015, 1, 1), end=date(2020, 1, 1))
        a = walk_forward(window, 12, 3, 3, 21)
        b = walk_forward(window, 12, 3, 3, 21)
        assert a == b


class TestAnchoredWalkForward:
    def test_train_start_never_moves(self) -> None:
        window = DateWindow(start=date(2015, 1, 1), end=date(2019, 1, 1))
        splits = anchored_walk_forward(window, 12, 3, 21)
        assert len(splits) >= 2
        assert all(s.train.start == window.start for s in splits)

    def test_train_window_expands_each_split(self) -> None:
        window = DateWindow(start=date(2015, 1, 1), end=date(2019, 1, 1))
        splits = anchored_walk_forward(window, 12, 3, 21)
        for a, b in zip(splits, splits[1:], strict=False):
            assert b.train.end > a.train.end


class TestHoldout:
    def test_holdout_is_excluded_from_routine_window(self) -> None:
        window = DateWindow(start=date(2015, 1, 1), end=date(2025, 1, 1))
        routine, holdout = split_holdout(window, holdout_months=12)
        assert routine.end < window.end
        assert holdout.start == routine.end
        assert holdout.end == window.end

    def test_zero_holdout_months_is_a_noop_on_routine_window(self) -> None:
        window = DateWindow(start=date(2015, 1, 1), end=date(2025, 1, 1))
        routine, _holdout = split_holdout(window, holdout_months=0)
        assert routine == window

    def test_rejects_holdout_that_swallows_the_whole_window(self) -> None:
        window = DateWindow(start=date(2024, 1, 1), end=date(2024, 6, 1))
        with pytest.raises(ValueError):
            split_holdout(window, holdout_months=24)


class TestEmbargoValidation:
    def test_warns_when_embargo_shorter_than_max_feature_lookback(self) -> None:
        spec = _spec_with_feature("mom_12_1")  # lookback_days = 253
        warnings = validate_embargo(embargo_days=21, spec=spec)
        assert warnings
        assert "253" in warnings[0]
        assert "21" in warnings[0]

    def test_no_warning_when_embargo_covers_lookback(self) -> None:
        spec = _spec_with_feature("adv_20")  # lookback_days = 20
        warnings = validate_embargo(embargo_days=21, spec=spec)
        assert warnings == []

    def test_compute_min_embargo_days_matches_max_feature_lookback(self) -> None:
        spec = _spec_with_feature("vol_63")
        assert compute_min_embargo_days(spec) == 64
