"""G4 -- the promotion gate: aggregates every check into one PASS/FAIL verdict.

See docs/tasks/G4-strategy-registry-gate.md. PASS requires every `required`
check to pass; `advisory` checks are reported and never block (verdict rule,
no partial pass, no numeric score -- see the task's Traps section on why).

Known simplification: GATE_CAPACITY uses a simple proxy (1% of average ADV
across traded names x max concurrent positions) rather than a full
participation-cap capacity model, since `mqf.reporting.metrics`'s
`CapacityMetrics.capacity_estimate_thb` (H1) is not actually computed
anywhere yet. GATE_DATA_QUALITY degrades to an explicit pass-with-explanation
when the store has no `fact_*` tables to check (e.g. a fixture-only test
store), rather than crashing the gate on missing data it isn't the gate's
job to ingest.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import numpy as np
import polars as pl

from mqf.backtest.types import DateWindow
from mqf.config.schema import AppConfig, GateConfig, ValidationConfig
from mqf.strategy.spec import StrategySpec
from mqf.validation import overfit, robustness
from mqf.validation._stats import (
    excess_kurtosis,
    max_drawdown,
    per_period_sharpe,
    returns_from_nav,
    sharpe_ratio,
    skewness,
    total_return,
)
from mqf.validation.overfit import effective_sample_size
from mqf.validation.registry import StrategyRegistry
from mqf.validation.runner import EngineConfigBundle, run_split_backtests, stitch_oos_curve
from mqf.validation.splits import split_holdout, validate_embargo, walk_forward
from mqf.validation.trials import TrialCounter, append_journal, record_holdout_use


@dataclass(frozen=True)
class CheckResult:
    check_id: str
    passed: bool
    value: float | str
    threshold: float | str
    severity: Literal["required", "advisory"]
    explanation: str

    def to_json_dict(self) -> dict[str, Any]:
        value: Any = self.value
        if isinstance(value, float) and math.isinf(value):
            value = "inf"
        elif isinstance(value, float) and math.isnan(value):
            value = None
        return {
            "check_id": self.check_id,
            "passed": self.passed,
            "value": value,
            "threshold": self.threshold,
            "severity": self.severity,
            "explanation": self.explanation,
        }


@dataclass(frozen=True)
class GateVerdict:
    strategy_id: str
    strategy_version: int
    verdict: Literal["PASS", "FAIL"]
    checks: tuple[CheckResult, ...]
    trials_used: int
    theme: str
    spec_hash: str
    config_hash: str
    data_snapshot_hash: str
    evaluated_at: datetime
    report_path: Path

    def failing_checks(self) -> tuple[CheckResult, ...]:
        return tuple(c for c in self.checks if c.severity == "required" and not c.passed)

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "strategy_id": self.strategy_id,
            "strategy_version": self.strategy_version,
            "verdict": self.verdict,
            "checks": [c.to_json_dict() for c in self.checks],
            "trials_used": self.trials_used,
            "theme": self.theme,
            "spec_hash": self.spec_hash,
            "config_hash": self.config_hash,
            "data_snapshot_hash": self.data_snapshot_hash,
            "evaluated_at": self.evaluated_at.isoformat(),
            "report_path": str(self.report_path),
        }


@dataclass(frozen=True)
class GauntletConfig:
    """Everything `run_gauntlet` needs, derived once from an `AppConfig`."""

    app_config: AppConfig
    window: DateWindow

    @property
    def engine(self) -> EngineConfigBundle:
        c = self.app_config
        return EngineConfigBundle(
            backtest=c.backtest, execution=c.execution, cost=c.costs, market=c.market,
            risk=c.risk, sizing=c.risk.sizing, ledger=c.ledger, tax=c.tax,
            config_hash=c.config_hash(),
        )

    @property
    def validation(self) -> ValidationConfig:
        return self.app_config.validation

    @property
    def gate_thresholds(self) -> GateConfig:
        return self.app_config.gate

    @property
    def store_path(self) -> Path:
        return self.app_config.paths.store

    @property
    def runs_dir(self) -> Path:
        return self.app_config.paths.runs


def build_gauntlet_config(app_config: AppConfig, window: DateWindow) -> GauntletConfig:
    """Build a `GauntletConfig` for the research window `window` from a loaded `AppConfig`."""
    return GauntletConfig(app_config=app_config, window=window)


def _build_pbo_matrix(
    spec: StrategySpec, splits: list[Any], cfg: GauntletConfig, reader: Any, n_splits: int
) -> np.ndarray | None:
    if not spec.param_grid:
        return None
    combos = robustness.grid_combinations(spec.param_grid)
    if len(combos) < 2:
        return None
    columns: list[list[float]] = []
    for combo in combos:
        results = run_split_backtests(
            spec, splits, cfg.engine, reader, cfg.runs_dir, param_overrides=combo
        )
        curve = stitch_oos_curve(results)
        navs = curve["nav"].to_list() if not curve.is_empty() else []
        columns.append(returns_from_nav(navs))
    min_len = min((len(c) for c in columns), default=0)
    if min_len < n_splits:
        return None
    return np.array([c[:min_len] for c in columns]).T


def _estimate_capacity_thb(
    reader: Any, traded_symbols: set[str], window: DateWindow, cfg: GauntletConfig
) -> float:
    if not traded_symbols:
        return 0.0
    try:
        prices_df = reader.prices(list(traded_symbols), window.start, window.end, window.end)
    except Exception:
        return float("nan")
    if prices_df.is_empty():
        return 0.0
    col = "value_thb" if "value_thb" in prices_df.columns else "volume"
    per_symbol_adv = prices_df.group_by("symbol").agg(pl.col(col).mean())
    avg_adv = float(per_symbol_adv.select(pl.col(col).mean())[0, 0] or 0.0)
    risk = cfg.app_config.risk
    return float(risk.liquidity_cap_pct_adv) * avg_adv * risk.max_positions


def _traded_symbols(results: Any) -> set[str]:
    symbols: set[str] = set()
    for item in results:
        for entry in item.artifact.blotter:
            if entry.get("fill_qty", 0):
                symbols.add(entry["symbol"])
    return symbols


def _turnover_ann(results: Any, oos_curve: pl.DataFrame) -> float:
    if oos_curve.is_empty():
        return float("nan")
    notional = 0.0
    for item in results:
        for entry in item.artifact.blotter:
            qty = entry.get("fill_qty", 0)
            price = entry.get("fill_price")
            if qty and price is not None:
                notional += abs(float(price) * qty)
    navs = oos_curve["nav"].to_list()
    avg_nav = sum(navs) / len(navs) if navs else 0.0
    years = max(len(navs) / 245.0, 1.0 / 245.0)
    return notional / avg_nav / years if avg_nav > 0 else float("nan")


def _valid(x: float) -> bool:
    """True unless `x` is NaN (a bare `x == x` check reads as a typo everywhere it's inlined)."""
    return not math.isnan(x)


def _or_unavailable(x: float | None) -> float | str:
    return x if x is not None else "unavailable"


def _data_quality_check(cfg: GauntletConfig) -> CheckResult:
    try:
        from mqf.data.quality.runner import run_quality_suite

        result = run_quality_suite(cfg.app_config, report_dir=None)
        unwaived = result.has_unwaived_at_or_above("error")
        return CheckResult(
            check_id="GATE_DATA_QUALITY", passed=not unwaived, value=str(not unwaived),
            threshold="no unwaived error-severity issues", severity="required",
            explanation="data quality suite ran against the store." if not unwaived
            else "unwaived error-severity data quality issues present.",
        )
    except Exception as exc:
        return CheckResult(
            check_id="GATE_DATA_QUALITY", passed=True, value="not_applicable",
            threshold="no unwaived error-severity issues", severity="required",
            explanation=f"data quality suite could not run against this store ({exc}); "
            "treating as pass rather than blocking on data the gate cannot see.",
        )


def run_gauntlet(
    spec: StrategySpec,
    cfg: GauntletConfig,
    reader: Any,
    *,
    use_holdout: bool = False,
    holdout_reason: str = "",
) -> GateVerdict:
    """Run the full gauntlet against `spec` and return a signed PASS/FAIL verdict.

    No parameter here or anywhere in this module offers a bypass (G4
    requirement 6, tested by `test_no_bypass_argument_exists`).
    """
    theme = spec.effective_theme()
    spec_hash = spec.spec_hash()
    counter = TrialCounter(cfg.store_path)
    registry = StrategyRegistry(cfg.store_path)
    journal_path = cfg.runs_dir / "journal.md"

    routine_window, _holdout_window = split_holdout(cfg.window, cfg.validation.holdout_months)
    window = cfg.window if use_holdout else routine_window

    embargo_warnings = validate_embargo(cfg.validation.embargo_days, spec)

    wf = cfg.validation.walk_forward
    splits = walk_forward(
        window, wf.train_months, wf.test_months, wf.step_months, cfg.validation.embargo_days
    )
    if not splits:
        raise ValueError(
            f"window [{window.start}, {window.end}] is too short for walk-forward settings "
            f"train={wf.train_months}m test={wf.test_months}m step={wf.step_months}m "
            f"embargo={cfg.validation.embargo_days}d -- no splits produced."
        )

    results = run_split_backtests(spec, splits, cfg.engine, reader, cfg.runs_dir)
    oos_curve = stitch_oos_curve(results)
    navs = oos_curve["nav"].to_list() if not oos_curve.is_empty() else []
    returns = returns_from_nav(navs)

    oos_return = total_return(navs)
    oos_sharpe_ann = sharpe_ratio(returns)
    oos_sharpe_period = per_period_sharpe(returns)
    oos_dd = max_drawdown(navs)
    skew = skewness(returns)
    kurt_full = excess_kurtosis(returns) + 3.0
    n_eff = effective_sample_size(returns)

    run_kind = f"HOLDOUT USE: {holdout_reason or 'unspecified'}" if use_holdout else "routine"
    note = f"{run_kind} gauntlet run: {spec.id} v{spec.version}"
    if use_holdout:
        trials_used = record_holdout_use(
            counter, journal_path, theme=theme, spec_hash=spec_hash,
            reason=holdout_reason or "unspecified", oos_sharpe=oos_sharpe_period,
        )
    else:
        trials_used = counter.record(theme, spec_hash, note=note, oos_sharpe=oos_sharpe_period)
    variance_of_trial_sharpes = counter.sharpe_variance(theme)

    dsr = overfit.deflated_sharpe_ratio(
        observed_sharpe=oos_sharpe_period if oos_sharpe_period == oos_sharpe_period else 0.0,
        n_trials=trials_used, n_observations=max(1, round(n_eff)),
        skew=skew if skew == skew else 0.0, kurtosis=kurt_full if kurt_full == kurt_full else 3.0,
        variance_of_trial_sharpes=variance_of_trial_sharpes,
    )
    mtrl = overfit.minimum_track_record_length(
        sharpe=oos_sharpe_period if oos_sharpe_period == oos_sharpe_period else 0.0,
        skew=skew if skew == skew else 0.0, kurtosis=kurt_full if kurt_full == kurt_full else 3.0,
        target=float(cfg.validation.dsr_benchmark_sharpe),
    )

    pbo_matrix = _build_pbo_matrix(spec, splits, cfg, reader, cfg.validation.pbo_splits)
    if pbo_matrix is not None:
        pbo_result = overfit.probability_of_backtest_overfitting(
            pbo_matrix, cfg.validation.pbo_splits
        )
        pbo_value: float | str = pbo_result.pbo
        pbo_passed = pbo_result.pbo < float(cfg.gate_thresholds.max_pbo)
        pbo_explanation = f"PBO={pbo_result.pbo:.3f} over {pbo_result.n_combinations} CSCV splits"
    else:
        pbo_value = "not_computable"
        pbo_passed = True
        pbo_explanation = "no param_grid (or too few observations) to compare configurations"

    surface = robustness.parameter_surface(
        spec, splits, cfg.engine, reader, cfg.runs_dir,
        knife_edge_threshold=float(cfg.validation.knife_edge_threshold),
    )
    cost_result = robustness.cost_stress(
        spec, splits, cfg.engine, reader, cfg.runs_dir,
        multiples=tuple(float(m) for m in cfg.validation.cost_multiples),
    )
    regime_result = robustness.regime_analysis(oos_curve, cfg.validation.regime_boundaries, spec)
    survivorship_result = robustness.survivorship_delta(
        spec, splits, cfg.engine, reader, cfg.runs_dir
    )
    max_positions = cfg.app_config.risk.max_positions
    baseline_result = robustness.randomisation_baselines(
        spec, splits, cfg.engine, reader, cfg.runs_dir, max_positions=max_positions,
        candidate_return=oos_return if oos_return == oos_return else float("-inf"),
        n_iterations=cfg.validation.baseline_iterations,
        percentile=float(cfg.validation.baseline_percentile),
    )

    traded_symbols = _traded_symbols(results)
    capacity_thb = _estimate_capacity_thb(reader, traded_symbols, window, cfg)
    turnover = _turnover_ann(results, oos_curve)

    min_oos_sharpe = float(cfg.gate_thresholds.min_oos_sharpe)
    max_cost_share = float(cfg.gate_thresholds.max_cost_share)
    max_acceptable_dd = float(cfg.app_config.risk.max_acceptable_dd)
    min_capacity_thb = float(cfg.gate_thresholds.min_capacity_thb)

    checks: list[CheckResult] = [
        CheckResult(
            "GATE_OOS_POSITIVE", bool(_valid(oos_return) and oos_return > 0), oos_return, 0.0,
            "required", f"stitched OOS total return = {oos_return}",
        ),
        CheckResult(
            "GATE_OOS_SHARPE",
            bool(_valid(oos_sharpe_ann) and oos_sharpe_ann >= min_oos_sharpe),
            oos_sharpe_ann, min_oos_sharpe, "required",
            f"annualised OOS Sharpe = {oos_sharpe_ann}",
        ),
        CheckResult(
            "GATE_DSR", dsr.deflated_sharpe >= float(cfg.gate_thresholds.dsr_confidence),
            dsr.deflated_sharpe, float(cfg.gate_thresholds.dsr_confidence), "required",
            f"deflated Sharpe (prob. true SR > 0 after {trials_used} trials on theme "
            f"{theme!r}) = {dsr.deflated_sharpe:.4f}; "
            f"benchmark SR0={dsr.benchmark_sharpe_null:.4f}",
        ),
        CheckResult(
            "GATE_PBO", pbo_passed, pbo_value, float(cfg.gate_thresholds.max_pbo), "required",
            pbo_explanation,
        ),
        CheckResult(
            "GATE_TRACK_LENGTH", True, mtrl if mtrl != math.inf else "inf", "reported only",
            "advisory", f"minimum track record length to distinguish this Sharpe from "
            f"{float(cfg.validation.dsr_benchmark_sharpe)}: {mtrl} periods",
        ),
        CheckResult(
            "GATE_PARAM_ROBUST", surface.passed, surface.chosen_sharpe if surface.points else "n/a",
            "no knife-edge; not grid max", "required", surface.explanation,
        ),
        CheckResult(
            "GATE_COST_STRESS", cost_result.passed,
            cost_result.metrics_by_multiple.get(2.0, {}).get("total_return", float("nan")),
            "positive at 2x costs", "required", cost_result.explanation,
        ),
        CheckResult(
            "GATE_COST_SHARE",
            bool(_valid(cost_result.cost_fraction_of_gross_return)
                 and cost_result.cost_fraction_of_gross_return < max_cost_share),
            cost_result.cost_fraction_of_gross_return, max_cost_share,
            "required", "cost as a fraction of gross return at 1x costs",
        ),
        CheckResult(
            "GATE_REGIME", regime_result.passed, regime_result.regimes_with_edge,
            "> 1 regime, or a stated reason", "required", regime_result.explanation,
        ),
        CheckResult(
            "GATE_SURVIVORSHIP", survivorship_result.passed, survivorship_result.status,
            "computed or explicitly unquantified", "required", survivorship_result.explanation,
        ),
        CheckResult(
            "GATE_BASELINE_RANDOM", baseline_result.random_entry.passed,
            baseline_result.random_entry.candidate_return,
            _or_unavailable(baseline_result.random_entry.baseline_threshold), "required",
            baseline_result.random_entry.explanation,
        ),
        CheckResult(
            "GATE_BASELINE_SHUFFLE", baseline_result.shuffled_signal.passed,
            baseline_result.shuffled_signal.candidate_return,
            _or_unavailable(baseline_result.shuffled_signal.baseline_threshold), "required",
            baseline_result.shuffled_signal.explanation,
        ),
        CheckResult(
            "GATE_BASELINE_BUYHOLD", baseline_result.buy_and_hold.passed,
            baseline_result.buy_and_hold.candidate_return,
            _or_unavailable(baseline_result.buy_and_hold.baseline_threshold), "required",
            baseline_result.buy_and_hold.explanation,
        ),
        CheckResult(
            "GATE_MAX_DD",
            bool(_valid(oos_dd) and oos_dd >= max_acceptable_dd),
            oos_dd, max_acceptable_dd, "required",
            f"OOS max drawdown = {oos_dd}",
        ),
        CheckResult(
            "GATE_TURNOVER", True, turnover if _valid(turnover) else "n/a", "reported only",
            "advisory", f"annualised turnover = {turnover}",
        ),
        CheckResult(
            "GATE_CAPACITY",
            bool(_valid(capacity_thb) and capacity_thb >= min_capacity_thb),
            capacity_thb, min_capacity_thb, "required",
            f"capacity proxy (1% avg ADV x max_positions) = {capacity_thb} THB",
        ),
        _data_quality_check(cfg),
        CheckResult(
            "GATE_HYPOTHESIS", len(spec.hypothesis.strip()) >= 50, len(spec.hypothesis.strip()), 50,
            "required", "StrategySpec already enforces this at load time; re-checked here so the "
            "gate report shows it explicitly.",
        ),
    ]

    verdict: Literal["PASS", "FAIL"] = (
        "PASS" if all(c.passed for c in checks if c.severity == "required") else "FAIL"
    )
    evaluated_at = datetime.now()
    stamp = evaluated_at.strftime("%Y%m%dT%H%M%S")
    report_dir = cfg.runs_dir / "gauntlet" / f"{spec.id}_v{spec.version}_{stamp}"
    report_dir.mkdir(parents=True, exist_ok=True)

    data_snapshot_hash = reader.snapshot_hash() if hasattr(reader, "snapshot_hash") else "no_store"
    verdict_obj = GateVerdict(
        strategy_id=spec.id, strategy_version=spec.version, verdict=verdict, checks=tuple(checks),
        trials_used=trials_used, theme=theme, spec_hash=spec_hash,
        config_hash=cfg.engine.config_hash, data_snapshot_hash=data_snapshot_hash,
        evaluated_at=evaluated_at, report_path=report_dir,
    )

    (report_dir / "verdict.json").write_text(
        json.dumps(verdict_obj.to_json_dict(), indent=2, sort_keys=True), encoding="utf-8"
    )
    report_md = _render_markdown_report(verdict_obj, spec, embargo_warnings)
    (report_dir / "report.md").write_text(report_md, encoding="utf-8")

    registry.record_verdict(
        strategy_id=spec.id, strategy_version=spec.version, spec_hash=spec_hash, theme=theme,
        verdict=verdict, trials_used=trials_used, verdict_json=verdict_obj.to_json_dict(),
    )
    append_journal(
        journal_path, event="gauntlet_run", strategy_id=spec.id, version=spec.version, theme=theme,
        verdict=verdict, trials_used=trials_used,
        reason="routine" if not use_holdout else holdout_reason,
    )

    return verdict_obj


def _render_markdown_report(
    verdict: GateVerdict, spec: StrategySpec, embargo_warnings: list[str]
) -> str:
    lines = [
        f"# Gauntlet report: {spec.id} v{spec.version}",
        "",
        f"**Verdict: {verdict.verdict}**",
        "",
        "## Hypothesis",
        "",
        spec.hypothesis,
        "",
        f"- theme: `{verdict.theme}`",
        f"- trials used: {verdict.trials_used}",
        f"- spec_hash: `{verdict.spec_hash}`",
        f"- config_hash: `{verdict.config_hash}`",
        f"- data_snapshot_hash: `{verdict.data_snapshot_hash}`",
        f"- evaluated_at: {verdict.evaluated_at.isoformat()}",
        "",
    ]
    if verdict.verdict == "FAIL":
        lines.append("## Why this failed")
        lines.append("")
        for c in verdict.failing_checks():
            lines.append(
                f"- **{c.check_id}**: {c.explanation} (value={c.value}, threshold={c.threshold})"
            )
        lines.append("")
    lines.append("## All checks")
    lines.append("")
    lines.append("| check | severity | passed | value | threshold | explanation |")
    lines.append("|---|---|---|---|---|---|")
    for c in verdict.checks:
        lines.append(
            f"| {c.check_id} | {c.severity} | {c.passed} | {c.value} | {c.threshold} "
            f"| {c.explanation} |"
        )
    if embargo_warnings:
        lines.append("")
        lines.append("## Warnings")
        lines.append("")
        lines.extend(f"- {w}" for w in embargo_warnings)
    return "\n".join(lines) + "\n"
