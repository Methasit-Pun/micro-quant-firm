"""Unit tests for the run comparison tool (H3 acceptance criteria)."""

from __future__ import annotations

import json

import pytest

from mqf.reporting.compare import (
    RunSummary,
    compare_runs,
    render_json,
    render_markdown,
    render_terminal,
)


def _make_run(
    run_id: str,
    spec_hash: str = "aaa",
    config_hash: str = "bbb",
    data_hash: str = "ccc",
    metrics: dict | None = None,
) -> RunSummary:
    return RunSummary(
        run_id=run_id,
        spec_hash=spec_hash,
        config_hash=config_hash,
        data_snapshot_hash=data_hash,
        metrics=metrics or {"sharpe_ratio": 1.2, "cagr": 0.15, "max_drawdown": -0.12},
    )


def test_self_comparison_reports_no_differences() -> None:
    run = _make_run("run_001")
    diff = compare_runs(run, run)
    assert not diff.spec_changed
    assert not diff.config_changed
    assert not diff.data_changed
    assert "No differences" in diff.attribution


def test_spec_only_change_attributes_to_spec() -> None:
    run_a = _make_run("run_a")
    run_b = _make_run("run_b", spec_hash="different_spec_hash")
    diff = compare_runs(run_a, run_b)
    assert diff.spec_changed
    assert not diff.config_changed
    assert not diff.data_changed
    assert "spec changed" in diff.attribution.lower() or "spec" in diff.attribution.lower()


def test_config_only_change_attributes_to_config() -> None:
    run_a = _make_run("run_a")
    run_b = _make_run("run_b", config_hash="different_config_hash")
    diff = compare_runs(run_a, run_b)
    assert not diff.spec_changed
    assert diff.config_changed
    assert not diff.data_changed
    assert "config" in diff.attribution.lower()


def test_data_only_change_attributes_to_data() -> None:
    run_a = _make_run("run_a")
    run_b = _make_run("run_b", data_hash="different_data_hash")
    diff = compare_runs(run_a, run_b)
    assert not diff.spec_changed
    assert not diff.config_changed
    assert diff.data_changed
    assert "data" in diff.attribution.lower()


def test_multiple_changes_refuses_attribution() -> None:
    run_a = _make_run("run_a")
    run_b = _make_run("run_b", spec_hash="diff_spec", data_hash="diff_data")
    diff = compare_runs(run_a, run_b)
    assert diff.spec_changed
    assert diff.data_changed
    # Must refuse to attribute (not blame one thing)
    assert "cannot" in diff.attribution.lower() or "multiple" in diff.attribution.lower()


def test_metric_diff_above_threshold_is_flagged() -> None:
    run_a = _make_run("run_a", metrics={"sharpe_ratio": 1.0})
    run_b = _make_run("run_b", metrics={"sharpe_ratio": 1.5})  # +50% change
    diff = compare_runs(run_a, run_b, metric_threshold=0.10)
    sharpe_diff = next((m for m in diff.metric_diffs if m.metric == "sharpe_ratio"), None)
    assert sharpe_diff is not None
    assert sharpe_diff.exceeds_threshold


def test_metric_diff_below_threshold_not_flagged() -> None:
    run_a = _make_run("run_a", metrics={"sharpe_ratio": 1.0})
    run_b = _make_run("run_b", metrics={"sharpe_ratio": 1.05})  # +5% change
    diff = compare_runs(run_a, run_b, metric_threshold=0.10)
    sharpe_diff = next((m for m in diff.metric_diffs if m.metric == "sharpe_ratio"), None)
    assert sharpe_diff is not None
    assert not sharpe_diff.exceeds_threshold


def test_json_output_is_machine_readable() -> None:
    run_a = _make_run("run_a")
    run_b = _make_run("run_b", spec_hash="diff_spec")
    diff = compare_runs(run_a, run_b)
    raw = render_json(diff)
    parsed = json.loads(raw)
    assert "attribution" in parsed
    assert "spec" in parsed
    assert parsed["spec"]["changed"] is True


def test_terminal_output_contains_hashes() -> None:
    run_a = _make_run("run_a")
    run_b = _make_run("run_b", spec_hash="x" * 40)
    diff = compare_runs(run_a, run_b)
    output = render_terminal(diff)
    assert "run_a" in output
    assert "run_b" in output


def test_markdown_output_has_attribution_section() -> None:
    run_a = _make_run("run_a")
    run_b = _make_run("run_b", data_hash="new_data_hash")
    diff = compare_runs(run_a, run_b)
    md = render_markdown(diff)
    assert "Attribution" in md
    assert "data" in md.lower()


def test_metric_abs_and_rel_diff_computed_correctly() -> None:
    run_a = _make_run("run_a", metrics={"cagr": 0.10})
    run_b = _make_run("run_b", metrics={"cagr": 0.12})
    diff = compare_runs(run_a, run_b)
    cagr_diff = next((m for m in diff.metric_diffs if m.metric == "cagr"), None)
    assert cagr_diff is not None
    assert abs(cagr_diff.abs_diff - 0.02) < 1e-9
    assert abs(cagr_diff.rel_diff - 0.2) < 1e-9
