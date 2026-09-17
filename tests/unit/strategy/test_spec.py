"""Unit tests for StrategySpec validation (D4 acceptance criteria)."""

from __future__ import annotations

import hashlib
import pytest

import mqf.features  # noqa: F401 — populate feature registry

from mqf.strategy.spec import StrategySpec, validate_spec_against_registry


_VALID_SPEC_DATA = {
    "id": "test_reversal_v1",
    "hypothesis": (
        "Retail-driven overreaction in liquid SET mid-caps mean-reverts over 1 to 3 weeks. "
        "Foreign flow regime is used only as a filter, not as a selector."
    ),
    "version": 1,
    "author": "test",
    "created": "2026-09-17",
    "universe": "liquid_set",
    "features": [
        {"name": "rev_z_21", "params": {"n": 21, "winsorize": 0.02}},
        {"name": "adv_20"},
        {"name": "vol_63"},
    ],
    "signal": {
        "expression": "-1 * rev_z_21",
        "filters": ["adv_20 > 10000000", "vol_63 < 0.60"],
    },
    "rebalance": {"frequency": "weekly", "day": "monday", "execution": "next_open"},
    "sizing": {"method": "equal_weight", "target_positions": 10},
    "params": {"n": 21},
    "param_grid": {"n": [10, 15, 21, 30, 42]},
}


def test_valid_spec_loads() -> None:
    spec = StrategySpec.model_validate(_VALID_SPEC_DATA)
    assert spec.id == "test_reversal_v1"
    assert spec.version == 1


def test_spec_hash_stable() -> None:
    spec = StrategySpec.model_validate(_VALID_SPEC_DATA)
    h1 = spec.spec_hash()
    h2 = spec.spec_hash()
    assert h1 == h2


def test_spec_hash_changes_on_mutation() -> None:
    spec1 = StrategySpec.model_validate(_VALID_SPEC_DATA)
    data2 = {**_VALID_SPEC_DATA, "version": 2}
    spec2 = StrategySpec.model_validate(data2)
    assert spec1.spec_hash() != spec2.spec_hash()


def test_empty_hypothesis_fails_validation() -> None:
    data = {**_VALID_SPEC_DATA, "hypothesis": "too short"}
    with pytest.raises(Exception, match="hypothesis"):
        StrategySpec.model_validate(data)


def test_boilerplate_hypothesis_fails_min_length() -> None:
    data = {**_VALID_SPEC_DATA, "hypothesis": "x" * 10}
    with pytest.raises(Exception, match="hypothesis"):
        StrategySpec.model_validate(data)


def test_same_close_execution_rejected() -> None:
    data = {
        **_VALID_SPEC_DATA,
        "rebalance": {"frequency": "weekly", "day": "monday", "execution": "same_close"},
    }
    with pytest.raises(Exception, match="look-ahead"):
        StrategySpec.model_validate(data)


def test_unknown_key_in_spec_is_error() -> None:
    data = {**_VALID_SPEC_DATA, "unknown_field_xyz": "should_fail"}
    with pytest.raises(Exception):
        StrategySpec.model_validate(data)


def test_expression_with_undeclared_feature_fails() -> None:
    data = {
        **_VALID_SPEC_DATA,
        "signal": {
            "expression": "-1 * undeclared_feature_xyz",
            "filters": [],
        },
    }
    with pytest.raises(Exception, match="undeclared_feature_xyz"):
        StrategySpec.model_validate(data)


def test_filter_with_undeclared_feature_fails() -> None:
    data = {
        **_VALID_SPEC_DATA,
        "signal": {
            "expression": "-1 * rev_z_21",
            "filters": ["ghost_feature > 100"],
        },
    }
    with pytest.raises(Exception, match="ghost_feature"):
        StrategySpec.model_validate(data)


def test_param_grid_key_not_in_params_fails() -> None:
    data = {
        **_VALID_SPEC_DATA,
        "params": {},
        "param_grid": {"ghost_param": [1, 2, 3]},
    }
    with pytest.raises(Exception, match="ghost_param"):
        StrategySpec.model_validate(data)


def test_param_grid_current_value_not_in_grid_fails() -> None:
    data = {
        **_VALID_SPEC_DATA,
        "params": {"n": 99},
        "param_grid": {"n": [10, 15, 21]},  # 99 not in grid
    }
    with pytest.raises(Exception, match="n"):
        StrategySpec.model_validate(data)


def test_validate_against_registry_unknown_feature() -> None:
    data = {
        **_VALID_SPEC_DATA,
        "features": [{"name": "nonexistent_feature_abc"}],
        "signal": {"expression": "nonexistent_feature_abc", "filters": []},
    }
    # Signal expression validation happens first (expression references feature)
    # so let's build a spec that passes expression check but fails registry check
    data2 = {
        **_VALID_SPEC_DATA,
        "features": [{"name": "nonexistent_feature_abc"}],
        "signal": {"expression": "nonexistent_feature_abc * 1", "filters": []},
    }
    spec = StrategySpec.model_validate(data2)
    with pytest.raises(ValueError, match="nonexistent_feature_abc"):
        validate_spec_against_registry(spec)


def test_empty_id_fails() -> None:
    data = {**_VALID_SPEC_DATA, "id": ""}
    with pytest.raises(Exception, match="id"):
        StrategySpec.model_validate(data)


def test_to_canonical_yaml_round_trips() -> None:
    spec = StrategySpec.model_validate(_VALID_SPEC_DATA)
    yaml_str = spec.to_canonical_yaml()
    assert "test_reversal_v1" in yaml_str
    assert "hypothesis" in yaml_str
