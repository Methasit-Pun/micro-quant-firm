"""H2 acceptance criteria (docs/tasks/H2-tearsheet-reporting.md).

Builds a real `RunArtifact` end to end via `mqf.backtest.engine.run_backtest`
over a synthetic price panel (reusing the Epic G fixtures), then renders it
with `mqf.reporting.tearsheet.render_tearsheet` — no mocking of the tearsheet
module's own inputs, so these tests exercise the real engine-output schema
(`fill_qty`/`total_cost`, string-typed parquet columns, etc.), not an
idealised one.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from mqf.backtest.engine import run_backtest
from mqf.backtest.types import DateWindow
from mqf.config.schema import MetricsConfig as AppMetricsConfig
from mqf.config.schema import ReportingConfig
from mqf.reporting.tearsheet import REQUIRED_ASSUMPTION_KEYS, TearsheetError, render_tearsheet
from mqf.strategy.spec import StrategySpec
from tests.unit.validation.conftest import (
    BACKTEST_CFG,
    COST_CFG,
    EXEC_CFG,
    LEDGER_CFG,
    MARKET_CFG,
    RISK_CFG,
    TAX_CFG,
    SyntheticReader,
    make_synthetic_panel,
)

_WINDOW = DateWindow(start=date(2018, 4, 2), end=date(2018, 9, 28))


def _make_spec() -> StrategySpec:
    return StrategySpec.model_validate({
        "id": "tearsheet_fixture",
        "hypothesis": (
            "Fixture strategy for H2 tearsheet tests: ranks on 20-day average "
            "daily traded value as a crude liquidity-momentum proxy, rebalanced "
            "weekly. Not a real trading hypothesis."
        ),
        "version": 3,
        "universe": "test",
        "features": [{"name": "adv_20"}],
        "signal": {"expression": "adv_20", "filters": []},
        "entry": {"rank": "top_n", "n": 3},
        "exit": {"rules": [{"holding_days_gte": 5}]},
        "rebalance": {"frequency": "weekly", "day": "monday", "execution": "next_open"},
        "sizing": {"method": "equal_weight", "target_positions": 3},
        "params": {},
        "param_grid": {},
    })


@pytest.fixture(scope="module")
def run_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    panel = make_synthetic_panel()
    reader = SyntheticReader(panel)
    runs_dir = tmp_path_factory.mktemp("runs")
    artifact = run_backtest(
        spec=_make_spec(),
        window=_WINDOW,
        cfg=BACKTEST_CFG,
        execution_cfg=EXEC_CFG,
        cost_cfg=COST_CFG,
        market_cfg=MARKET_CFG,
        risk_cfg=RISK_CFG,
        sizing_cfg=RISK_CFG.sizing,
        ledger_cfg=LEDGER_CFG,
        tax_cfg=TAX_CFG,
        reader=reader,
        runs_dir=runs_dir,
        config_hash="fixture_config_hash",
    )
    return artifact.run_dir


@pytest.fixture(scope="module")
def app_metrics_cfg() -> AppMetricsConfig:
    return AppMetricsConfig()


@pytest.fixture(scope="module")
def reporting_cfg() -> ReportingConfig:
    return ReportingConfig()


# ── Acceptance criterion: run with no gate verdict renders "not yet gated" ──


def test_ungated_run_renders_not_yet_gated(run_dir, reporting_cfg, app_metrics_cfg):
    result = render_tearsheet(
        run_dir, reporting_cfg=reporting_cfg, app_metrics_cfg=app_metrics_cfg, store_path=None
    )
    assert "not yet gated" in result.markdown
    assert "not yet gated" in result.html
    # The verdict box (section 2) must be present, not merely omitted.
    assert "## 2. Verdict" in result.markdown


# ── Acceptance criterion: verbatim hypothesis and all three hashes ──────────


def test_report_includes_hypothesis_and_hashes(run_dir, reporting_cfg, app_metrics_cfg):
    result = render_tearsheet(
        run_dir, reporting_cfg=reporting_cfg, app_metrics_cfg=app_metrics_cfg, store_path=None
    )
    spec = _make_spec()
    assert spec.hypothesis in result.markdown
    assert spec.hypothesis in result.html
    assert spec.spec_hash() in result.markdown
    assert "config_hash" in result.markdown
    assert "fixture_config_hash" in result.markdown
    assert "data_snapshot_hash" in result.markdown
    assert "synthetic_fixture_v1" in result.markdown  # SyntheticReader.snapshot_hash()


# ── Acceptance criterion: OOS section before in-sample, labelled "not evidence" ──


def test_section_order_and_in_sample_label(run_dir, reporting_cfg, app_metrics_cfg):
    result = render_tearsheet(
        run_dir, reporting_cfg=reporting_cfg, app_metrics_cfg=app_metrics_cfg, store_path=None
    )
    md = result.markdown
    oos_idx = md.index("## 3. Out-of-sample performance")
    in_sample_idx = md.index("## 9. In-sample")
    assert oos_idx < in_sample_idx
    assert "**Not evidence.**" in md

    html_doc = result.html
    assert html_doc.index("3. Out-of-sample performance") < html_doc.index("9. In-sample")
    assert "Not evidence" in html_doc


# ── Acceptance criterion: assumptions section lists every required item ─────


def test_assumptions_section_lists_every_required_key(run_dir, reporting_cfg, app_metrics_cfg):
    result = render_tearsheet(
        run_dir, reporting_cfg=reporting_cfg, app_metrics_cfg=app_metrics_cfg, store_path=None
    )
    assumptions_json = (run_dir / "assumptions.json")
    import json

    on_disk = json.loads(assumptions_json.read_text(encoding="utf-8"))
    assert set(REQUIRED_ASSUMPTION_KEYS) == set(on_disk)  # the two lists must not drift apart

    for key in REQUIRED_ASSUMPTION_KEYS:
        assert key in result.markdown
        assert "missing from this run's artifacts" not in result.markdown.split(key, 1)[1][:200]
        assert key in result.html


# ── Acceptance criterion: HTML opens offline, no external src/href ──────────


def test_html_is_self_contained(run_dir, reporting_cfg, app_metrics_cfg):
    result = render_tearsheet(
        run_dir, reporting_cfg=reporting_cfg, app_metrics_cfg=app_metrics_cfg, store_path=None
    )
    import re

    for attr, value in re.findall(r'\b(src|href)="([^"]*)"', result.html):
        assert not value.startswith(("http://", "https://", "//")), (
            f"external {attr}={value!r} makes the report non-offline"
        )
    assert "<script" not in result.html  # no interactive JS in v1 (H2 requirement 2)


# ── Acceptance criterion: charts are labelled with units / net-gross status ─


def test_charts_are_labelled(run_dir, reporting_cfg, app_metrics_cfg):
    result = render_tearsheet(
        run_dir, reporting_cfg=reporting_cfg, app_metrics_cfg=app_metrics_cfg, store_path=None
    )
    assert "Equity curve (net asset value, THB)" in result.html
    assert "Underwater drawdown (net)" in result.html
    assert "Gross exposure over time" in result.html
    assert "Cumulative cost vs. cumulative gross return" in result.html


# ── Acceptance criterion: Markdown output is byte-identical across renders ──


def test_markdown_is_deterministic(run_dir, reporting_cfg, app_metrics_cfg):
    first = render_tearsheet(
        run_dir, reporting_cfg=reporting_cfg, app_metrics_cfg=app_metrics_cfg, store_path=None
    )
    second = render_tearsheet(
        run_dir, reporting_cfg=reporting_cfg, app_metrics_cfg=app_metrics_cfg, store_path=None
    )
    assert first.markdown == second.markdown


# ── Gate verdict integration: matched hashes surface it, mismatched ones don't ──


def _record_verdict(store_path: Path, *, spec_hash: str, config_hash: str, data_hash: str) -> None:
    from mqf.validation.registry import StrategyRegistry

    registry = StrategyRegistry(store_path)
    registry.record_verdict(
        strategy_id="tearsheet_fixture",
        strategy_version=3,
        spec_hash=spec_hash,
        theme="tearsheet_fixture",
        verdict="PASS",
        trials_used=1,
        verdict_json={
            "strategy_id": "tearsheet_fixture",
            "strategy_version": 3,
            "verdict": "PASS",
            "spec_hash": spec_hash,
            "config_hash": config_hash,
            "data_snapshot_hash": data_hash,
            "checks": [
                {
                    "check_id": "GATE_OOS_SHARPE", "passed": True, "value": 1.0,
                    "threshold": 0.5, "severity": "required", "explanation": "fixture check",
                },
                {
                    "check_id": "GATE_REGIME", "passed": True, "value": 2,
                    "threshold": "> 1 regime", "severity": "required",
                    "explanation": "two regimes with edge, fixture",
                },
            ],
        },
    )


def test_matching_gate_verdict_is_surfaced(
    run_dir, reporting_cfg, app_metrics_cfg, tmp_path_factory
):
    spec = _make_spec()
    store_path = tmp_path_factory.mktemp("store") / "mqf.duckdb"
    _record_verdict(
        store_path, spec_hash=spec.spec_hash(), config_hash="fixture_config_hash",
        data_hash="synthetic_fixture_v1",
    )
    result = render_tearsheet(
        run_dir, reporting_cfg=reporting_cfg, app_metrics_cfg=app_metrics_cfg,
        store_path=store_path,
    )
    assert "## 2. Verdict: PASS" in result.markdown
    assert "GATE_OOS_SHARPE" in result.markdown
    assert "two regimes with edge, fixture" in result.markdown
    assert "not yet gated" not in result.markdown


def test_mismatched_gate_verdict_is_not_attributed(
    run_dir, reporting_cfg, app_metrics_cfg, tmp_path_factory
):
    spec = _make_spec()
    store_path = tmp_path_factory.mktemp("store") / "mqf.duckdb"
    # A verdict on record for this strategy, but computed against different config —
    # must not be shown as if it verified this exact run.
    _record_verdict(
        store_path, spec_hash=spec.spec_hash(), config_hash="some_other_config_hash",
        data_hash="synthetic_fixture_v1",
    )
    result = render_tearsheet(
        run_dir, reporting_cfg=reporting_cfg, app_metrics_cfg=app_metrics_cfg,
        store_path=store_path,
    )
    assert "not yet gated" in result.markdown
    assert "## 2. Verdict: PASS" not in result.markdown


# ── Error handling ───────────────────────────────────────────────────────────


def test_missing_run_dir_raises_tearsheet_error(tmp_path):
    with pytest.raises(TearsheetError):
        render_tearsheet(tmp_path / "does_not_exist")
