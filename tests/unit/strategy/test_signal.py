"""Tests for the StrategySpec -> signal_fn compiler (mqf.strategy.signal).

This glue did not exist before Epic G: `run_backtest`'s `signal_fn` hook was
never wired to a real `StrategySpec`. These tests exercise the AST-to-polars
compiler directly (arithmetic, comparisons, rank/zscore/clip) and the full
`build_signal_fn` path against a small in-memory panel.
"""

from __future__ import annotations

from datetime import date

import polars as pl
import pytest

import mqf.features  # noqa: F401 - populate the feature registry
from mqf.strategy.signal import ExpressionCompileError, _compile, build_signal_fn
from mqf.strategy.spec import StrategySpec


def _panel(rows: list[dict]) -> pl.DataFrame:
    return pl.DataFrame(rows)


def _spec(expression: str, filters: list[str] | None = None) -> StrategySpec:
    return StrategySpec.model_validate({
        "id": "sig_test",
        "hypothesis": "Test fixture for the signal expression compiler, not a real strategy.",
        "version": 1,
        "universe": "test",
        "features": [{"name": "adv_20"}],
        "signal": {"expression": expression, "filters": filters or []},
        "entry": {"rank": "top_n", "n": 2},
        "exit": {"rules": [{"holding_days_gte": 1}]},
        "rebalance": {"frequency": "daily", "day": None, "execution": "next_open"},
        "sizing": {"method": "equal_weight", "target_positions": 2},
        "params": {},
        "param_grid": {},
    })


class TestCompileExpression:
    def test_arithmetic(self) -> None:
        import ast

        tree = ast.parse("adv_20 * 2 - 1", mode="eval")
        expr = _compile(tree.body)
        df = pl.DataFrame({"adv_20": [1.0, 2.0, 3.0]})
        result = df.select(expr.alias("score"))["score"].to_list()
        assert result == [1.0, 3.0, 5.0]

    def test_comparison_filter(self) -> None:
        import ast

        tree = ast.parse("adv_20 > 5", mode="eval")
        expr = _compile(tree.body)
        df = pl.DataFrame({"adv_20": [1.0, 10.0, 6.0]})
        result = df.select(expr.alias("mask"))["mask"].to_list()
        assert result == [False, True, True]

    def test_rank_is_monotonic_and_bounded(self) -> None:
        import ast

        tree = ast.parse("rank(adv_20)", mode="eval")
        expr = _compile(tree.body)
        df = pl.DataFrame({"adv_20": [10.0, 30.0, 20.0]})
        result = df.select(expr.alias("score"))["score"].to_list()
        assert result[1] > result[2] > result[0]
        assert all(0.0 <= r <= 1.0 for r in result)

    def test_zscore_mean_zero(self) -> None:
        import ast

        tree = ast.parse("zscore(adv_20)", mode="eval")
        expr = _compile(tree.body)
        df = pl.DataFrame({"adv_20": [1.0, 2.0, 3.0, 4.0]})
        result = df.select(expr.alias("score"))["score"].to_list()
        assert abs(sum(result) / len(result)) < 1e-9

    def test_clip(self) -> None:
        import ast

        tree = ast.parse("clip(adv_20, 0, 10)", mode="eval")
        expr = _compile(tree.body)
        df = pl.DataFrame({"adv_20": [-5.0, 5.0, 50.0]})
        result = df.select(expr.alias("score"))["score"].to_list()
        assert result == [0.0, 5.0, 10.0]

    def test_unknown_function_raises(self) -> None:
        import ast

        tree = ast.Expression(body=ast.parse("adv_20", mode="eval").body)
        call_node = ast.parse("bogus(adv_20)", mode="eval").body
        with pytest.raises(ExpressionCompileError):
            _compile(call_node)
        del tree


class TestBuildSignalFn:
    def test_returns_symbol_and_score_columns(self) -> None:
        from datetime import timedelta

        spec = _spec("adv_20")
        fn = build_signal_fn(spec)
        dates = [date(2024, 1, 2) + timedelta(days=i) for i in range(30)]
        rows = []
        for d in dates:
            for sym, vol in [("AAA", 1_000_000), ("BBB", 2_000_000), ("CCC", 500_000)]:
                rows.append({
                    "symbol": sym, "date": d, "open": 10.0, "high": 10.5, "low": 9.5,
                    "close": 10.0, "volume": vol, "value_thb": vol * 10.0, "is_halted": False,
                })
        panel = _panel(rows)
        result = fn(["AAA", "BBB", "CCC"], dates[-1], panel, {})
        assert set(result.columns) == {"symbol", "score"}
        assert set(result["symbol"].to_list()) == {"AAA", "BBB", "CCC"}

    def test_filter_excludes_symbols(self) -> None:
        spec = _spec("adv_20", filters=["adv_20 > 15000000"])
        fn = build_signal_fn(spec)
        dates = [date(2024, 1, 2), date(2024, 1, 3)]
        rows = []
        for d in dates:
            for sym, vol in [("AAA", 1_000_000), ("BBB", 2_000_000)]:
                rows.append({
                    "symbol": sym, "date": d, "open": 10.0, "high": 10.5, "low": 9.5,
                    "close": 10.0, "volume": vol, "value_thb": vol * 10.0, "is_halted": False,
                })
        panel = _panel(rows)
        result = fn(["AAA", "BBB"], dates[-1], panel, {})
        assert result.is_empty()

    def test_empty_symbol_list_returns_empty_frame(self) -> None:
        spec = _spec("adv_20")
        fn = build_signal_fn(spec)
        result = fn([], date(2024, 1, 2), _panel([]), {})
        assert result.is_empty()
