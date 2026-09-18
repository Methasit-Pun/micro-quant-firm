"""G4 headline acceptance criterion (docs/tasks/G4-strategy-registry-gate.md):

    "The overfit reference strategy (specs/reference/overfit_trap.yaml)
    receives FAIL, and the report names the failing checks."

Before Epic G, nothing in this repository could run `overfit_trap.yaml`
through anything -- `mqf/validation/__init__.py` was empty and `mqf validate
gauntlet` exited 2 naming "not implemented". This test is the actual proof
that PRD goal G3 ("a strategy cannot be promoted without surviving the
gauntlet") and the M3 exit criterion now hold.

The synthetic panel (see conftest.py) is zero-drift, zero-signal random-walk
data by construction: `overfit_trap.yaml` ranks purely on `adv_20`
(liquidity), which carries no information about future returns here, so the
gate should reject it regardless of which way the noise happens to fall on
any given run -- this is not a fixture rigged to fail one specific check.

The gate is run once per module (it is a real, if small, backtest gauntlet)
and every test asserts a different facet of that one verdict; only the
trial-counter and promotion tests need a second, independent invocation.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

import mqf.features  # noqa: F401 - populate the feature registry
from mqf.backtest.types import DateWindow
from mqf.config.schema import (
    AppConfig,
    GateConfig,
    PathsConfig,
    SourcesConfig,
    StoreConfig,
    ValidationConfig,
    WalkForwardConfig,
)
from mqf.strategy.loader import load_spec
from mqf.strategy.spec import validate_spec_against_registry
from mqf.validation.gate import GateVerdict, GauntletConfig, build_gauntlet_config, run_gauntlet
from mqf.validation.registry import PromotionRefused, StrategyRegistry

from .conftest import COST_CFG, MARKET_CFG, RISK_CFG, SyntheticReader, make_synthetic_panel

_SPEC_DIR = Path(__file__).resolve().parents[3] / "specs" / "reference"

# Small window, few symbols, few splits, few randomisation iterations: keeps
# this module's several engine-backed gate runs fast while still genuinely
# exercising every gate check end to end.
_WINDOW = DateWindow(start=date(2018, 1, 2), end=date(2018, 10, 1))
_TEST_VALIDATION_CFG = ValidationConfig(
    embargo_days=25,  # > adv_20's 20-day lookback
    holdout_months=0,
    walk_forward=WalkForwardConfig(train_months=4, test_months=2, step_months=2),
    pbo_splits=8,
    baseline_iterations=2,
    cost_multiples=["1.0", "2.0"],
)


def _app_config(tmp_path: Path) -> AppConfig:
    return AppConfig(
        paths=PathsConfig(
            store=tmp_path / "store.duckdb", lake=tmp_path / "lake", runs=tmp_path / "runs"
        ),
        costs=COST_CFG,
        market=MARKET_CFG,
        risk=RISK_CFG,
        sources=SourcesConfig(sources={}),
        store=StoreConfig(),
        validation=_TEST_VALIDATION_CFG,
        gate=GateConfig(min_capacity_thb="0"),  # synthetic ADV isn't a real capacity signal
    )


@pytest.fixture(scope="module")
def overfit_trap_spec():
    spec = load_spec(_SPEC_DIR / "overfit_trap.yaml")
    validate_spec_against_registry(spec)
    return spec


@pytest.fixture(scope="module")
def small_panel_reader() -> SyntheticReader:
    return SyntheticReader(make_synthetic_panel(n_symbols=6, n_years=1, seed=11))


@pytest.fixture(scope="module")
def gauntlet_run(
    tmp_path_factory, overfit_trap_spec, small_panel_reader
) -> tuple[GateVerdict, GauntletConfig]:
    tmp_path = tmp_path_factory.mktemp("gauntlet")
    cfg = build_gauntlet_config(_app_config(tmp_path), _WINDOW)
    verdict = run_gauntlet(overfit_trap_spec, cfg, small_panel_reader)
    return verdict, cfg


class TestOverfitTrapIsRejected:
    def test_gate_returns_fail(self, gauntlet_run) -> None:
        verdict, _cfg = gauntlet_run
        assert verdict.verdict == "FAIL"
        assert verdict.failing_checks(), "a FAIL verdict must name at least one failing check"

    def test_report_names_the_failing_checks(self, gauntlet_run) -> None:
        verdict, _cfg = gauntlet_run
        assert verdict.report_path.exists()
        report_md = (verdict.report_path / "report.md").read_text(encoding="utf-8")
        report_json = (verdict.report_path / "verdict.json").read_text(encoding="utf-8")

        assert "FAIL" in report_md
        assert "Why this failed" in report_md
        for check in verdict.failing_checks():
            assert check.check_id in report_md
        assert '"verdict": "FAIL"' in report_json

    def test_hypothesis_is_quoted_verbatim_in_the_report(self, gauntlet_run) -> None:
        verdict, _cfg = gauntlet_run
        report_md = (verdict.report_path / "report.md").read_text(encoding="utf-8")
        assert "DELIBERATE DATA-MINING ARTIFACT" in report_md

    def test_registry_records_a_candidate_status_not_promoted(self, gauntlet_run) -> None:
        verdict, cfg = gauntlet_run
        registry = StrategyRegistry(cfg.store_path)
        entry = registry.get(verdict.strategy_id, verdict.strategy_version)
        assert entry is not None
        assert entry.status == "CANDIDATE"
        assert entry.last_verdict == "FAIL"

    def test_promotion_is_refused_after_a_fail(self, gauntlet_run, overfit_trap_spec) -> None:
        verdict, cfg = gauntlet_run
        registry = StrategyRegistry(cfg.store_path)
        spec_hash = overfit_trap_spec.spec_hash()
        with pytest.raises(PromotionRefused):
            registry.promote(verdict.strategy_id, verdict.strategy_version, spec_hash)

    def test_trial_counter_increments_on_a_second_run(
        self, tmp_path: Path, overfit_trap_spec, small_panel_reader
    ) -> None:
        cfg = build_gauntlet_config(_app_config(tmp_path), _WINDOW)
        v1 = run_gauntlet(overfit_trap_spec, cfg, small_panel_reader)
        v2 = run_gauntlet(overfit_trap_spec, cfg, small_panel_reader)

        assert v2.trials_used == v1.trials_used + 1
        journal = (cfg.runs_dir / "journal.md").read_text(encoding="utf-8")
        assert journal.count("gauntlet_run") == 2


class TestGateHasNoBypass:
    def test_run_gauntlet_accepts_no_bypass_argument(self) -> None:
        import inspect

        params = inspect.signature(run_gauntlet).parameters
        forbidden = {"force", "bypass", "override", "skip", "ignore_failures"}
        found = forbidden & set(params)
        assert not found, f"run_gauntlet must not accept a bypass argument, found: {found}"
