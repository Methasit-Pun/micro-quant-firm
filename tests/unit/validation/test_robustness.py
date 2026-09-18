"""G3 acceptance criteria: parameter surface, cost stress, regime, survivorship, baselines.

Where a test needs a deterministic outcome (knife-edge detection, breakeven
interpolation, regime segmentation), it drives the pure decision logic
directly with constructed fixtures rather than through the engine -- a real
backtest's Sharpe is noisy by construction, which is the wrong tool for
proving a decision rule fires on exactly the case it should. Where a test
needs to prove the full pipeline (spec -> engine -> result) actually runs,
it uses the shared `synthetic_reader` fixture at a small scale.
"""

from __future__ import annotations

from datetime import date

import polars as pl

from mqf.strategy.spec import StrategySpec
from mqf.validation.robustness import (
    ParamPoint,
    _detect_knife_edge,
    _interpolate_breakeven,
    grid_combinations,
    regime_analysis,
    survivorship_delta,
)
from mqf.validation.runner import EngineConfigBundle

_NO_REGIME_REASON = (
    "A plain momentum strategy on liquid mid-caps with no stated reason to expect "
    "the edge to depend on any particular market period."
)


def _base_spec(hypothesis: str) -> StrategySpec:
    return StrategySpec.model_validate({
        "id": "robustness_test",
        "hypothesis": hypothesis,
        "version": 1,
        "universe": "test",
        "features": [{"name": "adv_20"}],
        "signal": {"expression": "adv_20", "filters": []},
        "entry": {"rank": "top_n", "n": 2},
        "exit": {"rules": [{"holding_days_gte": 1}]},
        "rebalance": {"frequency": "daily", "day": None, "execution": "next_open"},
        "sizing": {"method": "equal_weight", "target_positions": 2},
        "params": {},
        "param_grid": {},
    })


# ---------------------------------------------------------------------------
# 1. Parameter robustness surface -- knife-edge detection
# ---------------------------------------------------------------------------


class TestGridCombinations:
    def test_cartesian_product_of_all_grid_values(self) -> None:
        combos = grid_combinations({"a": [1, 2], "b": [10, 20]})
        assert len(combos) == 4
        assert {"a": 1, "b": 10} in combos
        assert {"a": 2, "b": 20} in combos

    def test_empty_grid_yields_no_combinations(self) -> None:
        assert grid_combinations({}) == []


class TestKnifeEdgeDetection:
    def test_fires_on_a_spike_shaped_surface(self) -> None:
        """Chosen point is a sharp local max; both neighbours collapse by >50%."""
        grid = {"lookback": [10, 15, 21, 30, 42]}
        points = [
            ParamPoint(params={"lookback": 10}, sharpe=0.1, total_return=0.01),
            ParamPoint(params={"lookback": 15}, sharpe=0.15, total_return=0.02),
            ParamPoint(params={"lookback": 21}, sharpe=1.5, total_return=0.30),  # the spike
            ParamPoint(params={"lookback": 30}, sharpe=0.2, total_return=0.02),
            ParamPoint(params={"lookback": 42}, sharpe=0.1, total_return=0.01),
        ]
        chosen = points[2]
        assert _detect_knife_edge(grid, points, chosen, threshold=0.5) is True

    def test_does_not_fire_on_a_plateau_shaped_surface(self) -> None:
        """Chosen point is the best, but its neighbours are nearly as good -- a plateau."""
        grid = {"lookback": [10, 15, 21, 30, 42]}
        points = [
            ParamPoint(params={"lookback": 10}, sharpe=0.6, total_return=0.10),
            ParamPoint(params={"lookback": 15}, sharpe=0.75, total_return=0.14),
            ParamPoint(params={"lookback": 21}, sharpe=0.8, total_return=0.15),
            ParamPoint(params={"lookback": 30}, sharpe=0.75, total_return=0.14),
            ParamPoint(params={"lookback": 42}, sharpe=0.6, total_return=0.10),
        ]
        chosen = points[2]
        assert _detect_knife_edge(grid, points, chosen, threshold=0.5) is False

    def test_does_not_fire_when_chosen_is_not_a_local_max(self) -> None:
        grid = {"lookback": [10, 21, 30]}
        points = [
            ParamPoint(params={"lookback": 10}, sharpe=0.5, total_return=0.1),
            ParamPoint(params={"lookback": 21}, sharpe=0.5, total_return=0.1),
            ParamPoint(params={"lookback": 30}, sharpe=0.9, total_return=0.2),
        ]
        assert _detect_knife_edge(grid, points, points[1], threshold=0.5) is False


# ---------------------------------------------------------------------------
# 2. Cost stress -- breakeven interpolation
# ---------------------------------------------------------------------------


class TestBreakevenInterpolation:
    def test_finds_the_crossing_multiple(self) -> None:
        metrics = {
            1.0: {"total_return": 0.10, "sharpe": 1.0, "total_costs_thb": 100.0},
            1.5: {"total_return": 0.05, "sharpe": 0.5, "total_costs_thb": 150.0},
            2.0: {"total_return": -0.02, "sharpe": -0.2, "total_costs_thb": 200.0},
            3.0: {"total_return": -0.20, "sharpe": -1.0, "total_costs_thb": 300.0},
        }
        breakeven = _interpolate_breakeven(metrics)
        assert breakeven is not None
        assert 1.5 < breakeven < 2.0

    def test_none_when_always_positive(self) -> None:
        metrics = {
            1.0: {"total_return": 0.10, "sharpe": 1.0, "total_costs_thb": 100.0},
            2.0: {"total_return": 0.05, "sharpe": 0.5, "total_costs_thb": 200.0},
            3.0: {"total_return": 0.01, "sharpe": 0.1, "total_costs_thb": 300.0},
        }
        assert _interpolate_breakeven(metrics) is None


# ---------------------------------------------------------------------------
# 3. Regime segmentation
# ---------------------------------------------------------------------------


def _curve(rows: list[tuple[str, float]]) -> pl.DataFrame:
    return pl.DataFrame({"date": [r[0] for r in rows], "nav": [r[1] for r in rows]})


class TestRegimeSegmentation:
    def test_fails_a_single_regime_edge_without_a_stated_reason(self) -> None:
        # Regime 1 (pre-boundary): flat. Regime 2 (post-boundary): strong uptrend.
        rows = [(f"2019-{m:02d}-01", 1.0) for m in range(1, 13)]
        rows += [(f"2020-{m:02d}-01", 1.0 + 0.05 * m) for m in range(1, 13)]
        curve = _curve(rows)
        spec = _base_spec(_NO_REGIME_REASON)
        result = regime_analysis(curve, boundaries=[date(2020, 1, 1)], spec=spec)
        assert result.regimes_with_edge == 1
        assert result.passed is False

    def test_passes_when_spec_states_a_regime_dependence_reason(self) -> None:
        rows = [(f"2019-{m:02d}-01", 1.0) for m in range(1, 13)]
        rows += [(f"2020-{m:02d}-01", 1.0 + 0.05 * m) for m in range(1, 13)]
        curve = _curve(rows)
        spec = _base_spec(
            "This strategy is explicitly regime-dependent: it only trades the dynamic "
            "price-band regime introduced by the 2023-24 SET rule changes."
        )
        result = regime_analysis(curve, boundaries=[date(2020, 1, 1)], spec=spec)
        assert result.regimes_with_edge == 1
        assert result.passed is True

    def test_passes_when_edge_present_in_more_than_one_regime(self) -> None:
        rows = [(f"2019-{m:02d}-01", 1.0 + 0.03 * m) for m in range(1, 13)]
        rows += [(f"2020-{m:02d}-01", 1.0 + 0.05 * m) for m in range(1, 13)]
        curve = _curve(rows)
        spec = _base_spec(_NO_REGIME_REASON)
        result = regime_analysis(curve, boundaries=[date(2020, 1, 1)], spec=spec)
        assert result.regimes_with_edge == 2
        assert result.passed is True

    def test_reports_sample_size_per_regime(self) -> None:
        rows = [(f"2019-{m:02d}-01", 1.0) for m in range(1, 13)]
        curve = _curve(rows)
        spec = _base_spec(_NO_REGIME_REASON)
        result = regime_analysis(curve, boundaries=[], spec=spec)
        assert len(result.regimes) == 1
        assert result.regimes[0].n_observations == 12


# ---------------------------------------------------------------------------
# 4. Survivorship delta
# ---------------------------------------------------------------------------


class TestSurvivorshipDelta:
    def test_unquantified_without_a_survivors_only_reader(
        self, synthetic_reader, engine_cfg: EngineConfigBundle, runs_dir
    ) -> None:
        spec = _base_spec("A plain momentum strategy used only to exercise survivorship_delta.")
        # survivors_only_reader=None short-circuits before touching splits at all.
        result = survivorship_delta(spec, [], engine_cfg, synthetic_reader, runs_dir, None)
        assert result.status == "UNQUANTIFIED"
        assert result.passed is True
        assert result.delta is None
