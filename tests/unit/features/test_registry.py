"""Unit tests for the feature registry (D1 acceptance criteria)."""

from __future__ import annotations

import pytest

import mqf.features  # noqa: F401 — populate registry


def test_all_price_volume_features_registered() -> None:
    from mqf.features.registry import all_features, is_registered

    expected = [
        "ret_1d", "ret_5d", "ret_21d", "ret_63d", "ret_252d",
        "mom_12_1", "rev_z_21", "zscore_price_60",
        "vol_21", "vol_63", "atr_14", "adv_20", "adv_60",
        "dist_from_high_252", "gap_open", "range_pct", "up_days_ratio_21",
    ]
    registry = all_features()
    for name in expected:
        assert is_registered(name), f"Feature {name!r} is not registered"


def test_all_flow_features_registered() -> None:
    from mqf.features.registry import is_registered

    expected = [
        "foreign_net_1d", "foreign_net_5d", "foreign_net_21d",
        "foreign_net_z_60", "foreign_streak", "foreign_net_pct_turnover",
        "institution_net_1d", "institution_net_5d", "institution_net_21d",
        "retail_net_1d", "retail_net_5d", "retail_net_21d",
        "prop_net_1d", "prop_net_5d", "prop_net_21d",
        "flow_regime",
    ]
    for name in expected:
        assert is_registered(name), f"Feature {name!r} is not registered"


def test_duplicate_registration_raises() -> None:
    from mqf.features.registry import DuplicateFeatureError, register

    @register("_test_dup_feature_a")
    class _FeatureA:
        pass

    with pytest.raises(DuplicateFeatureError, match="_test_dup_feature_a"):

        @register("_test_dup_feature_a")
        class _FeatureADup:
            pass

    # Clean up
    from mqf.features.registry import _REGISTRY
    _REGISTRY.pop("_test_dup_feature_a", None)


def test_unknown_feature_raises_with_helpful_message() -> None:
    from mqf.features.registry import UnknownFeatureError, get_feature

    with pytest.raises(UnknownFeatureError, match="nonexistent_feature_xyz"):
        get_feature("nonexistent_feature_xyz")


def test_get_feature_returns_class() -> None:
    from mqf.features.registry import get_feature

    cls = get_feature("mom_12_1")
    inst = cls()
    assert inst.name == "mom_12_1"
    assert inst.lookback_days == 253


def test_flow_features_are_market_level() -> None:
    from mqf.features.registry import get_feature

    for name in ["foreign_net_1d", "foreign_streak", "flow_regime", "foreign_net_z_60"]:
        cls = get_feature(name)
        inst = cls()
        assert inst.market_feature is True, f"{name} should be market_feature=True"


def test_price_features_are_not_market_level() -> None:
    from mqf.features.registry import get_feature

    for name in ["ret_1d", "mom_12_1", "vol_21", "adv_20"]:
        cls = get_feature(name)
        inst = cls()
        assert inst.market_feature is False, f"{name} should be market_feature=False"
