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
from mqf.validation.gate import build_gauntlet_config, run_gauntlet
from mqf.validation.registry import StrategyRegistry

from .conftest import COST_CFG, MARKET_CFG, RISK_CFG, SyntheticReader, make_synthetic_panel

_SPEC_DIR = Path(__file__).resolve().parents[3] / "specs" / "reference"

# A small window and a scaled-down validation config keep this test's engine
# reruns (base + cost stress + randomisation baselines) fast while still
# genuinely exercising every gate check.
_WINDOW = DateWindow(start=date(2018, 1, 2), end=date(2021, 1, 1))
_TEST_VALIDATION_CFG = ValidationConfig(
    embargo_days=25,  # > adv_20's 20-day lookback
    holdout_months=0,
    walk_forward=WalkForwardConfig(train_months=6, test_months=3, step_months=3),
    pbo_splits=8,
    baseline_iterations=5,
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


@pytest.fixture
def small_panel_reader():
    # A smaller panel than the session-scoped `synthetic_panel` keeps this
    # module's several engine-backed gate runs fast.
    return SyntheticReader(make_synthetic_panel(n_symbols=10, n_years=4, seed=11))


class TestOverfitTrapIsRejected:
    def test_gate_returns_fail(self, tmp_path: Path, small_panel_reader) -> None:
        spec = load_spec(_SPEC_DIR / "overfit_trap.yaml")
        validate_spec_against_registry(spec)

        cfg = build_gauntlet_config(_app_config(tmp_path), _WINDOW)
        verdict = run_gauntlet(spec, cfg, small_panel_reader)

        assert verdict.verdict == "FAIL"
        assert verdict.failing_checks(), "a FAIL verdict must name at least one failing check"

    def test_report_names_the_failing_checks(self, tmp_path: Path, small_panel_reader) -> None:
        spec = load_spec(_SPEC_DIR / "overfit_trap.yaml")
        cfg = build_gauntlet_config(_app_config(tmp_path), _WINDOW)
        verdict = run_gauntlet(spec, cfg, small_panel_reader)

        assert verdict.report_path.exists()
        report_md = (verdict.report_path / "report.md").read_text(encoding="utf-8")
        report_json = (verdict.report_path / "verdict.json").read_text(encoding="utf-8")

        assert "FAIL" in report_md
        assert "Why this failed" in report_md
        for check in verdict.failing_checks():
            assert check.check_id in report_md
        assert '"verdict": "FAIL"' in report_json

    def test_hypothesis_is_quoted_verbatim_in_the_report(
        self, tmp_path: Path, small_panel_reader
    ) -> None:
        spec = load_spec(_SPEC_DIR / "overfit_trap.yaml")
        cfg = build_gauntlet_config(_app_config(tmp_path), _WINDOW)
        verdict = run_gauntlet(spec, cfg, small_panel_reader)
        report_md = (verdict.report_path / "report.md").read_text(encoding="utf-8")
        assert "DELIBERATE DATA-MINING ARTIFACT" in report_md

    def test_trial_counter_increments_and_journal_is_written(
        self, tmp_path: Path, small_panel_reader
    ) -> None:
        spec = load_spec(_SPEC_DIR / "overfit_trap.yaml")
        cfg = build_gauntlet_config(_app_config(tmp_path), _WINDOW)

        v1 = run_gauntlet(spec, cfg, small_panel_reader)
        v2 = run_gauntlet(spec, cfg, small_panel_reader)

        assert v2.trials_used == v1.trials_used + 1
        journal = (cfg.runs_dir / "journal.md").read_text(encoding="utf-8")
        assert journal.count("gauntlet_run") == 2

    def test_registry_records_a_candidate_status_not_promoted(
        self, tmp_path: Path, small_panel_reader
    ) -> None:
        spec = load_spec(_SPEC_DIR / "overfit_trap.yaml")
        cfg = build_gauntlet_config(_app_config(tmp_path), _WINDOW)
        run_gauntlet(spec, cfg, small_panel_reader)

        registry = StrategyRegistry(cfg.store_path)
        entry = registry.get(spec.id, spec.version)
        assert entry is not None
        assert entry.status == "CANDIDATE"
        assert entry.last_verdict == "FAIL"

    def test_promotion_is_refused_after_a_fail(self, tmp_path: Path, small_panel_reader) -> None:
        from mqf.validation.registry import PromotionRefused

        spec = load_spec(_SPEC_DIR / "overfit_trap.yaml")
        cfg = build_gauntlet_config(_app_config(tmp_path), _WINDOW)
        run_gauntlet(spec, cfg, small_panel_reader)

        registry = StrategyRegistry(cfg.store_path)
        with pytest.raises(PromotionRefused):
            registry.promote(spec.id, spec.version, spec.spec_hash())


class TestGateHasNoBypass:
    def test_run_gauntlet_accepts_no_bypass_argument(self) -> None:
        import inspect

        from mqf.validation.gate import run_gauntlet as fn

        params = inspect.signature(fn).parameters
        forbidden = {"force", "bypass", "override", "skip", "ignore_failures"}
        assert forbidden.isdisjoint(params), (
            f"run_gauntlet must not accept a bypass argument, found: {forbidden & set(params)}"
        )
