"""Env override precedence, Decimal round-tripping, and quality waiver parsing (A2)."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from mqf.config.loader import load_config, load_quality_waivers

REPO_CONFIG_DIR = Path(__file__).resolve().parents[3] / "config"


def test_real_config_dir_loads_and_hashes() -> None:
    cfg = load_config(path=REPO_CONFIG_DIR, environ={})
    assert cfg.config_hash()
    assert isinstance(cfg.costs.commission_rate, Decimal)


def test_no_float_conversion_anywhere_in_decimal_fields() -> None:
    cfg = load_config(path=REPO_CONFIG_DIR, environ={})
    # 0.00157 has an exact decimal string form; if it had round-tripped through
    # float first (Decimal(0.00157)) it would carry dozens of garbage digits.
    assert cfg.costs.commission_rate == Decimal("0.00157")
    assert str(cfg.costs.commission_rate) == "0.00157"


def test_env_override_sets_nested_value() -> None:
    cfg = load_config(
        path=REPO_CONFIG_DIR,
        environ={"MQF_RISK__MAX_POSITION_WEIGHT": "0.10"},
    )
    assert cfg.risk.max_position_weight == Decimal("0.10")


def test_env_override_precedence_over_yaml_default() -> None:
    default_cfg = load_config(path=REPO_CONFIG_DIR, environ={})
    assert default_cfg.risk.max_positions == 15

    overridden = load_config(
        path=REPO_CONFIG_DIR,
        environ={"MQF_RISK__MAX_POSITIONS": "8"},
    )
    assert overridden.risk.max_positions == 8


def test_explicit_overrides_apply_after_env() -> None:
    cfg = load_config(
        path=REPO_CONFIG_DIR,
        environ={"MQF_RISK__MAX_POSITIONS": "8"},
        overrides={"risk": {"max_positions": 5}},
    )
    assert cfg.risk.max_positions == 5


def test_quality_waivers_empty_by_default() -> None:
    waivers = load_quality_waivers(REPO_CONFIG_DIR / "quality_waivers.yaml")
    assert waivers == []


def test_quality_waiver_requires_reason_and_expiry(tmp_path: Path) -> None:
    waiver_file = tmp_path / "quality_waivers.yaml"
    waiver_file.write_text(
        "- check_id: Q-009\n"
        "  scope: 'AAV:2020-01-01..2020-06-30'\n"
        "  reason: 'known suspension'\n"
        "  expires_on: 2026-12-31\n",
        encoding="utf-8",
    )
    waivers = load_quality_waivers(waiver_file)
    assert len(waivers) == 1
    assert waivers[0].check_id == "Q-009"
    assert waivers[0].expires_on == date(2026, 12, 31)


def test_quality_waiver_missing_reason_fails(tmp_path: Path) -> None:
    from pydantic import ValidationError

    waiver_file = tmp_path / "quality_waivers.yaml"
    waiver_file.write_text(
        "- check_id: Q-009\n  scope: 'AAV'\n  reason: ''\n  expires_on: 2026-12-31\n",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        load_quality_waivers(waiver_file)
