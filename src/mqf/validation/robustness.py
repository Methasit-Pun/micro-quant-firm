"""G3 -- parameter, cost, regime, survivorship, and randomisation robustness tests.

See docs/tasks/G3-robustness-suite.md. Every test here operates on stitched
out-of-sample results (requirement 2); regime_analysis operates directly on
the stitched curve, the other four re-run the engine under a perturbation
(a param combo, a cost multiple, a restricted universe, a randomised signal)
and compare.

Known simplifications, stated plainly rather than papered over:
  - `survivorship_delta` needs a reader that can serve a delisted-name-
    inclusive universe distinctly from a survivors-only one. `run_backtest`
    does not yet have that distinction wired in (it trades whatever symbols
    have a bar on the day; see B2/C4) -- this function accepts an optional
    second reader for when that plumbing exists, and otherwise returns the
    explicit `UNQUANTIFIED` result the task spec allows for exactly this case.
  - regime_analysis approximates "the spec states a reason for regime
    dependence" by checking `spec.hypothesis` for the word "regime", since
    `StrategySpec` has no dedicated structured field for it.
  - "buy-and-hold" is approximated as an equal-weight, unranked selection
    capped at `risk_cfg.max_positions` (the system enforces a hard position
    cap; a literal whole-universe buy-and-hold would violate its own risk
    rules), not a literal index-fund benchmark.
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import numpy as np
import polars as pl

from mqf.strategy.signal import SignalFn, build_signal_fn
from mqf.strategy.spec import SizingDef, StrategySpec
from mqf.validation._stats import returns_from_nav, sharpe_ratio, total_return
from mqf.validation.runner import (
    EngineConfigBundle,
    SplitResults,
    run_split_backtests,
    stitch_oos_curve,
)
from mqf.validation.splits import Split

# ---------------------------------------------------------------------------
# 1. Parameter robustness surface
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ParamPoint:
    params: dict[str, Any]
    sharpe: float
    total_return: float


@dataclass(frozen=True)
class SurfaceResult:
    points: tuple[ParamPoint, ...]
    chosen_params: dict[str, Any]
    chosen_sharpe: float
    chosen_rank: int | None  # 1 = single best in the grid; None if no grid declared
    knife_edge: bool
    passed: bool
    explanation: str


def grid_combinations(param_grid: dict[str, list[Any]]) -> list[dict[str, Any]]:
    """Cartesian product of `param_grid`'s values, as a list of `{key: value}` dicts."""
    if not param_grid:
        return []
    keys = sorted(param_grid)
    combos = itertools.product(*(param_grid[k] for k in keys))
    return [dict(zip(keys, combo, strict=True)) for combo in combos]


def parameter_surface(
    spec: StrategySpec,
    splits: list[Split],
    cfg: EngineConfigBundle,
    reader: Any,
    runs_dir: Path,
    *,
    knife_edge_threshold: float = 0.5,
) -> SurfaceResult:
    """Run the full `param_grid`, locate the chosen point, and check for a knife-edge optimum."""
    if not spec.param_grid:
        return SurfaceResult(
            points=(), chosen_params={}, chosen_sharpe=float("nan"), chosen_rank=None,
            knife_edge=False, passed=True,
            explanation="spec declares no param_grid; parameter-robustness is not applicable.",
        )

    combos = grid_combinations(spec.param_grid)
    points: list[ParamPoint] = []
    for combo in combos:
        results = run_split_backtests(
            spec, splits, cfg, reader, runs_dir, param_overrides=combo
        )
        curve = stitch_oos_curve(results)
        navs = curve["nav"].to_list() if not curve.is_empty() else []
        returns = returns_from_nav(navs)
        points.append(
            ParamPoint(
                params=combo, sharpe=sharpe_ratio(returns), total_return=total_return(navs)
            )
        )

    chosen_key = {
        k: spec.params.get(k, next(iter(spec.param_grid[k]))) for k in spec.param_grid
    }
    chosen_point = next((p for p in points if p.params == chosen_key), points[0])
    ranked = sorted(
        points, key=lambda p: (p.sharpe if p.sharpe == p.sharpe else -1e18), reverse=True
    )
    chosen_rank = ranked.index(chosen_point) + 1

    knife_edge = _detect_knife_edge(spec.param_grid, points, chosen_point, knife_edge_threshold)
    passed = not knife_edge and chosen_rank != 1
    explanation = (
        f"chosen params {chosen_key} rank {chosen_rank}/{len(points)} by OOS Sharpe "
        f"({chosen_point.sharpe:.3f}); knife_edge={knife_edge}."
    )
    if chosen_rank == 1:
        explanation += " The chosen parameter is the single best point in the grid."
    return SurfaceResult(
        points=tuple(points), chosen_params=chosen_key, chosen_sharpe=chosen_point.sharpe,
        chosen_rank=chosen_rank, knife_edge=knife_edge, passed=passed, explanation=explanation,
    )


def _detect_knife_edge(
    param_grid: dict[str, list[Any]],
    points: list[ParamPoint],
    chosen: ParamPoint,
    threshold: float,
) -> bool:
    by_params = {tuple(sorted(p.params.items())): p for p in points}
    found_neighbour = False
    for key, grid_values in param_grid.items():
        values = list(grid_values)
        idx = values.index(chosen.params[key])
        for neighbour_idx in (idx - 1, idx + 1):
            if not 0 <= neighbour_idx < len(values):
                continue
            neighbour_params = dict(chosen.params, **{key: values[neighbour_idx]})
            neighbour = by_params.get(tuple(sorted(neighbour_params.items())))
            if neighbour is None or neighbour.sharpe != neighbour.sharpe:  # NaN check
                continue
            found_neighbour = True
            if chosen.sharpe <= 0 or chosen.sharpe != chosen.sharpe:
                if neighbour.sharpe >= chosen.sharpe:
                    return False  # not even a local max
                continue
            if neighbour.sharpe >= chosen.sharpe:
                return False  # a plateau/increasing neighbour -- not a spike
            degrade = (chosen.sharpe - neighbour.sharpe) / abs(chosen.sharpe)
            if degrade <= threshold:
                return False  # a gentle slope -- not a spike
    return found_neighbour


# ---------------------------------------------------------------------------
# 2. Cost stress
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CostStressResult:
    metrics_by_multiple: dict[float, dict[str, float]]
    breakeven_multiple: float | None
    cost_fraction_of_gross_return: float
    passed: bool
    explanation: str


def cost_stress(
    spec: StrategySpec,
    splits: list[Split],
    cfg: EngineConfigBundle,
    reader: Any,
    runs_dir: Path,
    multiples: Sequence[float] = (1.0, 1.5, 2.0, 3.0),
) -> CostStressResult:
    """Re-run at each cost multiple; report the breakeven multiple and gross-return cost share."""
    metrics: dict[float, dict[str, float]] = {}
    for m in multiples:
        m_dec = Decimal(str(m))
        scaled_cost = cfg.cost.model_copy(
            update={
                "commission_rate": cfg.cost.commission_rate * m_dec,
                "commission_min_thb": cfg.cost.commission_min_thb * m_dec,
                "trading_fee_rate": cfg.cost.trading_fee_rate * m_dec,
                "clearing_fee_rate": cfg.cost.clearing_fee_rate * m_dec,
                "regulatory_fee_rate": cfg.cost.regulatory_fee_rate * m_dec,
            }
        )
        scaled_cfg = replace(cfg, cost=scaled_cost)
        results = run_split_backtests(spec, splits, scaled_cfg, reader, runs_dir)
        curve = stitch_oos_curve(results)
        navs = curve["nav"].to_list() if not curve.is_empty() else []
        returns = returns_from_nav(navs)
        total_costs = sum(float(r.artifact.metrics.get("total_costs", 0)) for r in results)
        ret = total_return(navs)
        metrics[m] = {
            "total_return": ret,
            "sharpe": sharpe_ratio(returns),
            "total_costs_thb": total_costs,
        }

    breakeven = _interpolate_breakeven(metrics)
    baseline = metrics.get(1.0, {})
    gross_return_thb = baseline.get("total_return", float("nan"))
    cost_share = (
        baseline.get("total_costs_thb", 0.0) / abs(gross_return_thb)
        if gross_return_thb == gross_return_thb and gross_return_thb != 0
        else float("nan")
    )

    two_x = metrics.get(2.0)
    passed_2x = bool(two_x and two_x["total_return"] > 0 and two_x["sharpe"] > 0)
    explanation = (
        f"breakeven cost multiple={breakeven}; at 2x costs: "
        f"{metrics.get(2.0, {})}; cost share of gross return at 1x={cost_share:.2f}"
        if cost_share == cost_share
        else f"breakeven cost multiple={breakeven}; at 2x costs: {metrics.get(2.0, {})}"
    )
    return CostStressResult(
        metrics_by_multiple=metrics, breakeven_multiple=breakeven,
        cost_fraction_of_gross_return=cost_share, passed=passed_2x, explanation=explanation,
    )


def _interpolate_breakeven(metrics: dict[float, dict[str, float]]) -> float | None:
    points = sorted(metrics.items())
    for (m1, s1), (m2, s2) in zip(points, points[1:], strict=False):
        r1, r2 = s1["total_return"], s2["total_return"]
        if r1 >= 0 > r2:
            frac = r1 / (r1 - r2) if (r1 - r2) != 0 else 0.0
            return m1 + frac * (m2 - m1)
    return None


# ---------------------------------------------------------------------------
# 3. Regime segmentation
# ---------------------------------------------------------------------------

DEFAULT_REGIME_BOUNDARIES: tuple[date, ...] = (date(2020, 3, 1), date(2023, 6, 1))


@dataclass(frozen=True)
class RegimeMetrics:
    label: str
    start: date
    end: date
    n_observations: int
    total_return: float
    sharpe: float


@dataclass(frozen=True)
class RegimeResult:
    regimes: tuple[RegimeMetrics, ...]
    regimes_with_edge: int
    passed: bool
    explanation: str


def regime_analysis(
    oos_curve: pl.DataFrame, boundaries: Sequence[date], spec: StrategySpec
) -> RegimeResult:
    """Segment the OOS curve at `boundaries`; fail a single-regime edge lacking a stated reason."""
    if oos_curve.is_empty():
        return RegimeResult(
            regimes=(), regimes_with_edge=0, passed=False, explanation="empty OOS curve."
        )
    dates = [
        d if isinstance(d, date) else date.fromisoformat(str(d))
        for d in oos_curve["date"].to_list()
    ]
    navs = oos_curve["nav"].to_list()
    cut_points = [dates[0], *sorted(boundaries), dates[-1]]

    regimes: list[RegimeMetrics] = []
    for i in range(len(cut_points) - 1):
        lo, hi = cut_points[i], cut_points[i + 1]
        is_last = i == len(cut_points) - 2
        idx = [j for j, d in enumerate(dates) if (lo <= d < hi) or (is_last and d == hi)]
        if not idx:
            continue
        seg_navs = [navs[j] for j in idx]
        seg_returns = (
            [seg_navs[k] / seg_navs[k - 1] - 1.0 for k in range(1, len(seg_navs))]
            if len(seg_navs) > 1
            else []
        )
        regimes.append(
            RegimeMetrics(
                label=f"{lo}..{hi}", start=lo, end=hi, n_observations=len(idx),
                total_return=total_return(seg_navs), sharpe=sharpe_ratio(seg_returns),
            )
        )

    edge_regimes = sum(
        1 for r in regimes if r.total_return == r.total_return and r.total_return > 0
    )
    states_reason = "regime" in spec.hypothesis.lower()
    passed = edge_regimes != 1 or states_reason or len(regimes) <= 1
    explanation = (
        f"{edge_regimes}/{len(regimes)} regimes show a positive edge; "
        f"spec states a regime-dependence reason: {states_reason}. "
        + "; ".join(f"{r.label} n={r.n_observations} ret={r.total_return:.3f}" for r in regimes)
    )
    return RegimeResult(
        regimes=tuple(regimes), regimes_with_edge=edge_regimes, passed=passed,
        explanation=explanation,
    )


# ---------------------------------------------------------------------------
# 4. Survivorship delta
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SurvivorshipResult:
    status: Literal["QUANTIFIED", "UNQUANTIFIED"]
    delta: float | None
    passed: bool
    explanation: str


def survivorship_delta(
    spec: StrategySpec,
    splits: list[Split],
    cfg: EngineConfigBundle,
    full_reader: Any,
    runs_dir: Path,
    survivors_only_reader: Any | None = None,
) -> SurvivorshipResult:
    """Compare full (incl. delisted) vs. survivors-only universe performance.

    Returns `UNQUANTIFIED` (still a pass, per the task's own escape hatch)
    when no survivors-only reader is supplied -- see the module docstring.
    """
    if survivors_only_reader is None:
        return SurvivorshipResult(
            status="UNQUANTIFIED", delta=None, passed=True,
            explanation=(
                "no survivors-only universe reader supplied; run_backtest does not yet "
                "distinguish a delisted-inclusive universe from a survivors-only one "
                "(B2/C4). Reporting UNQUANTIFIED rather than a number that hides the gap."
            ),
        )

    full_curve = stitch_oos_curve(run_split_backtests(spec, splits, cfg, full_reader, runs_dir))
    survivors_curve = stitch_oos_curve(
        run_split_backtests(spec, splits, cfg, survivors_only_reader, runs_dir)
    )
    full_ret = (
        total_return(full_curve["nav"].to_list()) if not full_curve.is_empty() else float("nan")
    )
    surv_ret = (
        total_return(survivors_curve["nav"].to_list())
        if not survivors_curve.is_empty()
        else float("nan")
    )
    delta = surv_ret - full_ret
    return SurvivorshipResult(
        status="QUANTIFIED", delta=delta, passed=True,
        explanation=f"survivors-only return {surv_ret:.3f} vs full-universe return {full_ret:.3f} "
        f"(delta={delta:.3f}).",
    )


# ---------------------------------------------------------------------------
# 5. Randomisation baselines
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BaselineRun:
    kind: str
    candidate_return: float
    baseline_returns: tuple[float, ...]
    percentile: float
    baseline_threshold: float | None
    passed: bool
    explanation: str


@dataclass(frozen=True)
class BaselineResult:
    random_entry: BaselineRun
    shuffled_signal: BaselineRun
    buy_and_hold: BaselineRun


def _random_signal_fn(seed: int) -> SignalFn:
    rng = np.random.default_rng(seed)

    def fn(
        symbols: Sequence[str], as_of: date, prices_df: pl.DataFrame, params: dict[str, Any]
    ) -> pl.DataFrame:
        del as_of, prices_df, params
        syms = list(symbols)
        if not syms:
            return pl.DataFrame({"symbol": [], "score": []})
        return pl.DataFrame({"symbol": syms, "score": rng.random(len(syms)).tolist()})

    return fn


def _shuffled_signal_fn(spec: StrategySpec, seed: int) -> SignalFn:
    real_fn = build_signal_fn(spec)
    rng = np.random.default_rng(seed)

    def fn(
        symbols: Sequence[str], as_of: date, prices_df: pl.DataFrame, params: dict[str, Any]
    ) -> pl.DataFrame:
        df = real_fn(symbols, as_of, prices_df, params)
        if df.is_empty():
            return df
        scores = df["score"].to_numpy().copy()
        rng.shuffle(scores)
        return df.with_columns(pl.Series("score", scores))

    return fn


def _buy_and_hold_spec(spec: StrategySpec, max_positions: int) -> StrategySpec:
    return spec.model_copy(
        update={
            "sizing": SizingDef(method="equal_weight", target_positions=max_positions),
            "param_grid": {},
        }
    )


def _buy_and_hold_signal_fn() -> SignalFn:
    def fn(
        symbols: Sequence[str], as_of: date, prices_df: pl.DataFrame, params: dict[str, Any]
    ) -> pl.DataFrame:
        del as_of, prices_df, params
        syms = list(symbols)
        return pl.DataFrame({"symbol": syms, "score": [1.0] * len(syms)})

    return fn


def _stitched_return(
    spec: StrategySpec, splits: list[Split], cfg: EngineConfigBundle, reader: Any, runs_dir: Path,
    signal_fn: SignalFn,
) -> float:
    results: SplitResults = run_split_backtests(
        spec, splits, cfg, reader, runs_dir, signal_fn=signal_fn
    )
    curve = stitch_oos_curve(results)
    if curve.is_empty():
        return float("nan")
    return total_return(curve["nav"].to_list())


def randomisation_baselines(
    spec: StrategySpec,
    splits: list[Split],
    cfg: EngineConfigBundle,
    reader: Any,
    runs_dir: Path,
    *,
    max_positions: int,
    candidate_return: float,
    n_iterations: int = 100,
    percentile: float = 95.0,
    seed: int = 42,
) -> BaselineResult:
    """Three controls, `n_iterations` runs each; the candidate must beat each at `percentile`."""
    random_returns = [
        _stitched_return(spec, splits, cfg, reader, runs_dir, _random_signal_fn(seed + i))
        for i in range(n_iterations)
    ]
    random_returns = [r for r in random_returns if r == r]  # drop NaN
    random_threshold = (
        float(np.percentile(random_returns, percentile)) if random_returns else None
    )

    shuffled_returns = [
        _stitched_return(
            spec, splits, cfg, reader, runs_dir, _shuffled_signal_fn(spec, seed + i)
        )
        for i in range(n_iterations)
    ]
    shuffled_returns = [r for r in shuffled_returns if r == r]
    shuffled_threshold = (
        float(np.percentile(shuffled_returns, percentile)) if shuffled_returns else None
    )

    bh_spec = _buy_and_hold_spec(spec, max_positions)
    bh_return = _stitched_return(
        bh_spec, splits, cfg, reader, runs_dir, _buy_and_hold_signal_fn()
    )

    return BaselineResult(
        random_entry=BaselineRun(
            kind="random_entry", candidate_return=candidate_return,
            baseline_returns=tuple(random_returns), percentile=percentile,
            baseline_threshold=random_threshold,
            passed=random_threshold is not None and candidate_return > random_threshold,
            explanation=f"candidate={candidate_return:.3f} vs random-entry p{percentile:.0f}="
            f"{random_threshold}",
        ),
        shuffled_signal=BaselineRun(
            kind="shuffled_signal", candidate_return=candidate_return,
            baseline_returns=tuple(shuffled_returns), percentile=percentile,
            baseline_threshold=shuffled_threshold,
            passed=shuffled_threshold is not None and candidate_return > shuffled_threshold,
            explanation=f"candidate={candidate_return:.3f} vs shuffled-signal p{percentile:.0f}="
            f"{shuffled_threshold}",
        ),
        buy_and_hold=BaselineRun(
            kind="buy_and_hold", candidate_return=candidate_return, baseline_returns=(bh_return,),
            percentile=100.0, baseline_threshold=bh_return,
            passed=bh_return == bh_return and candidate_return > bh_return,
            explanation=f"candidate={candidate_return:.3f} vs buy-and-hold={bh_return:.3f}",
        ),
    )


__all__ = [
    "DEFAULT_REGIME_BOUNDARIES",
    "BaselineResult",
    "BaselineRun",
    "CostStressResult",
    "ParamPoint",
    "RegimeMetrics",
    "RegimeResult",
    "SurfaceResult",
    "SurvivorshipResult",
    "cost_stress",
    "grid_combinations",
    "parameter_surface",
    "randomisation_baselines",
    "regime_analysis",
    "survivorship_delta",
]
