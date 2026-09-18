"""G1 -- run a StrategySpec across a set of Splits and stitch the OOS curve.

See docs/tasks/G1-validation-splits.md. Every statistic downstream of this
module (G2 overfit stats, G3 robustness, G4 gate checks) is computed on the
*stitched out-of-sample* curve this module produces, never on in-sample
results (G1 requirement 3).

Known simplification vs. the full task spec: `mqf.backtest.engine` has no
parameter re-fitting mechanism (a spec's `params` are fixed data, not fit
from a training window), so "re-fit inside walk-forward using only that
split's training data" (G1 requirement 5) is not yet applicable -- there is
nothing to fit. Only the out-of-sample (test) leg of each split is executed;
train windows are not backtested since Epic G never reads their outcome.
Splits execute sequentially rather than in parallel (G1 requirement 7's
"where the machine allows" is not yet exercised); ordering is deterministic
either way.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import polars as pl

from mqf.backtest.engine import RunArtifact, run_backtest
from mqf.config.schema import (
    BacktestRunConfig,
    CostConfig,
    ExecutionConfig,
    LedgerConfig,
    MarketConfig,
    RiskConfig,
    SizingConfig,
    TaxConfig,
)
from mqf.strategy.signal import SignalFn, build_signal_fn
from mqf.strategy.spec import StrategySpec
from mqf.validation.splits import Split


@dataclass(frozen=True)
class EngineConfigBundle:
    """Everything `run_backtest` needs besides the spec, window, and reader."""

    backtest: BacktestRunConfig
    execution: ExecutionConfig
    cost: CostConfig
    market: MarketConfig
    risk: RiskConfig
    sizing: SizingConfig
    ledger: LedgerConfig
    tax: TaxConfig
    config_hash: str = ""


@dataclass(frozen=True)
class SplitResult:
    split: Split
    artifact: RunArtifact


@dataclass(frozen=True)
class SplitResults:
    items: tuple[SplitResult, ...]

    def __iter__(self) -> Any:
        return iter(self.items)

    def __len__(self) -> int:
        return len(self.items)


def run_split_backtests(
    spec: StrategySpec,
    splits: list[Split],
    cfg: EngineConfigBundle,
    reader: Any,
    runs_dir: Path,
    *,
    signal_fn: SignalFn | None = None,
    param_overrides: dict[str, Any] | None = None,
) -> SplitResults:
    """Run the out-of-sample leg of every split and return the artifacts, in order.

    `signal_fn` defaults to compiling one from `spec`; callers that need to
    swap it out (randomisation baselines: random entry, shuffled signal) pass
    their own. `param_overrides` merges over `spec.params`, used by the
    parameter-robustness grid.
    """
    fn = signal_fn if signal_fn is not None else build_signal_fn(spec)
    effective_params = {**spec.params, **(param_overrides or {})}

    results: list[SplitResult] = []
    for split in splits:
        artifact = run_backtest(
            spec=spec,
            window=split.test,
            cfg=cfg.backtest,
            execution_cfg=cfg.execution,
            cost_cfg=cfg.cost,
            market_cfg=cfg.market,
            risk_cfg=cfg.risk,
            sizing_cfg=cfg.sizing,
            ledger_cfg=cfg.ledger,
            tax_cfg=cfg.tax,
            reader=reader,
            runs_dir=runs_dir,
            config_hash=cfg.config_hash,
            signal_fn=lambda symbols, as_of, prices_df, _params, _fn=fn, _ov=effective_params: _fn(
                symbols, as_of, prices_df, _ov
            ),
        )
        results.append(SplitResult(split=split, artifact=artifact))
    return SplitResults(items=tuple(results))


def stitch_oos_curve(results: SplitResults) -> pl.DataFrame:
    """Concatenate out-of-sample segments into one continuous, return-chained equity curve.

    Each split's backtest starts fresh at `initial_capital`, so segments are
    chained by return (not by raw nav level): the curve is continuous and its
    length equals the sum of the test segments' lengths.
    """
    ordered = sorted(results.items, key=lambda r: r.split.test.start)
    rows: list[dict[str, Any]] = []
    running_nav = 1.0
    for item in ordered:
        curve = item.artifact.equity_curve
        if not curve:
            continue
        base = float(curve[0]["nav"])
        if base == 0:
            continue
        for entry in curve:
            scaled = running_nav * (float(entry["nav"]) / base)
            rows.append({"date": entry["date"], "nav": scaled, "split": item.split.name})
        running_nav = running_nav * (float(curve[-1]["nav"]) / base)
    if not rows:
        return pl.DataFrame({"date": [], "nav": [], "split": []})
    return pl.DataFrame(rows)
