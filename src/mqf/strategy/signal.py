"""StrategySpec -> backtest `signal_fn` glue.

`mqf.backtest.engine.run_backtest` accepts an optional
`signal_fn(symbols, as_of, prices_df, params) -> DataFrame[symbol, score]`.
Nothing before this module turned a declarative `StrategySpec` (features +
a restricted expression) into that callable — `mqf backtest run` and the
validation gauntlet both need it, so it lives on the `strategy` side of the
layer boundary (strategy sits above `features` in the import-linter layers).

The expression itself is never `eval`'d (D4 requirement 3): the AST that
`mqf.strategy.expression` already validated is compiled once, at spec-load
time, into a `polars.Expr` tree. `rank`/`zscore` are inherently
cross-sectional, so compilation happens against one date's symbol panel
(one row per symbol) rather than per scalar.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Sequence
from datetime import date
from typing import Any

import polars as pl

from mqf.features.base import Feature
from mqf.features.engine import compute_features
from mqf.features.registry import instantiate_feature
from mqf.strategy.expression import parse_expressions
from mqf.strategy.spec import StrategySpec

SignalFn = Callable[[Sequence[str], date, pl.DataFrame, dict[str, Any]], pl.DataFrame]

_BINOPS: dict[type[ast.operator], Callable[[pl.Expr, pl.Expr], pl.Expr]] = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.Div: lambda a, b: a / b,
    ast.FloorDiv: lambda a, b: a // b,
    ast.Mod: lambda a, b: a % b,
    ast.Pow: lambda a, b: a**b,
}

_CMPOPS: dict[type[ast.cmpop], Callable[[pl.Expr, pl.Expr], pl.Expr]] = {
    ast.Lt: lambda a, b: a < b,
    ast.LtE: lambda a, b: a <= b,
    ast.Gt: lambda a, b: a > b,
    ast.GtE: lambda a, b: a >= b,
    ast.Eq: lambda a, b: a == b,
    ast.NotEq: lambda a, b: a != b,
}


class ExpressionCompileError(ValueError):
    """Raised when a validated expression AST cannot be compiled to a polars Expr.

    Should not happen for anything that passed `mqf.strategy.expression`
    validation; if it does, the two modules' allow-lists have drifted apart.
    """


def _compile_call(node: ast.Call) -> pl.Expr:
    assert isinstance(node.func, ast.Name)  # guaranteed by expression.py validation
    fname = node.func.id
    args = [_compile(a) for a in node.args]

    if fname == "abs":
        return args[0].abs()
    if fname == "log":
        return args[0].log()
    if fname == "rank":
        # Percentile rank in [0, 1], cross-sectional over the current panel.
        n = pl.len().cast(pl.Float64)
        return pl.when(n > 1).then((args[0].rank(method="average") - 1) / (n - 1)).otherwise(0.5)
    if fname == "zscore":
        std = args[0].std()
        return pl.when(std > 0).then((args[0] - args[0].mean()) / std).otherwise(0.0)
    if fname == "clip":
        if len(args) != 3:
            raise ExpressionCompileError("clip(x, lo, hi) takes exactly 3 arguments")
        return args[0].clip(args[1], args[2])
    raise ExpressionCompileError(f"no compiler rule for function {fname!r}")


def _compile(node: ast.expr) -> pl.Expr:
    if isinstance(node, ast.Name):
        return pl.col(node.id)
    if isinstance(node, ast.Constant):
        return pl.lit(node.value)
    if isinstance(node, ast.BinOp):
        op = _BINOPS.get(type(node.op))
        if op is None:
            raise ExpressionCompileError(f"no compiler rule for operator {type(node.op).__name__}")
        return op(_compile(node.left), _compile(node.right))
    if isinstance(node, ast.UnaryOp):
        operand = _compile(node.operand)
        if isinstance(node.op, ast.UAdd):
            return operand
        if isinstance(node.op, ast.USub):
            return -operand
        if isinstance(node.op, ast.Not):
            return operand.not_()
        raise ExpressionCompileError(f"no compiler rule for unary op {type(node.op).__name__}")
    if isinstance(node, ast.BoolOp):
        values = [_compile(v) for v in node.values]
        is_and = isinstance(node.op, ast.And)
        expr = values[0]
        for v in values[1:]:
            expr = (expr & v) if is_and else (expr | v)
        return expr
    if isinstance(node, ast.Compare):
        left = _compile(node.left)
        result: pl.Expr | None = None
        for cmp_op, comparator in zip(node.ops, node.comparators, strict=True):
            cmp_fn = _CMPOPS.get(type(cmp_op))
            if cmp_fn is None:
                raise ExpressionCompileError(
                    f"no compiler rule for comparator {type(cmp_op).__name__}"
                )
            right = _compile(comparator)
            clause = cmp_fn(left, right)
            result = clause if result is None else (result & clause)
            left = right
        assert result is not None
        return result
    if isinstance(node, ast.Call):
        return _compile_call(node)
    raise ExpressionCompileError(f"no compiler rule for AST node {type(node).__name__}")


class _PanelReader:
    """Adapts an already-fetched price panel to the `AsOfReader.prices` shape.

    `run_backtest` fetches the full window's price data once, up front, and
    hands it to `signal_fn` as `prices_df` on every call. `compute_features`
    wants a reader it can query — so this wraps the in-memory panel rather
    than re-fetching from the store, which also means no as_of leakage is
    possible: there is nothing beyond `prices_df` to leak from.
    """

    def __init__(self, panel: pl.DataFrame) -> None:
        self._panel = panel

    def prices(
        self,
        symbols: Sequence[str] | None,
        start: date,
        end: date,
        as_of: date,  # noqa: ARG002 - the panel is already as-of filtered by the caller
        adjusted: bool = True,  # noqa: ARG002 - panel is already in its final adjusted form
    ) -> pl.DataFrame:
        df = self._panel
        if symbols is not None:
            df = df.filter(pl.col("symbol").is_in(list(symbols)))
        return df.filter((pl.col("date") >= start) & (pl.col("date") <= end))

    def trading_days(self, start: date, end: date) -> list[date]:
        dates = self._panel.filter((pl.col("date") >= start) & (pl.col("date") <= end))["date"]
        return sorted(dates.unique().to_list())

    def fundamentals(
        self, symbols: Sequence[str], metrics: Sequence[str], as_of: date
    ) -> pl.DataFrame:
        raise NotImplementedError("_PanelReader only serves the price panel it was built from")

    def investor_flows(self, start: date, end: date, as_of: date) -> pl.DataFrame:
        raise NotImplementedError("_PanelReader only serves the price panel it was built from")

    def announcements(
        self, symbols: Sequence[str] | None, start: date, end: date, as_of: date
    ) -> pl.DataFrame:
        raise NotImplementedError("_PanelReader only serves the price panel it was built from")

    def security_master(self, as_of: date) -> pl.DataFrame:
        raise NotImplementedError("_PanelReader only serves the price panel it was built from")

    def index_membership(self, index_name: str, as_of: date) -> frozenset[str]:
        raise NotImplementedError("_PanelReader only serves the price panel it was built from")

    def snapshot_hash(self) -> str:
        raise NotImplementedError("_PanelReader only serves the price panel it was built from")


def build_signal_fn(spec: StrategySpec) -> SignalFn:
    """Compile `spec.signal` and `spec.filters` once; return a `run_backtest` signal_fn.

    The returned callable computes every declared feature on the fly from the
    `prices_df` panel it is given each rebalance, evaluates the filters and
    signal expression cross-sectionally, and returns `(symbol, score)`.
    """
    declared = frozenset(f.name for f in spec.features)
    signal_ast, filter_asts = parse_expressions(
        spec.signal.expression, spec.signal.filters, declared
    )
    signal_expr = _compile(signal_ast.body)
    filter_exprs = [_compile(f.body) for f in filter_asts]

    feature_specs = list(spec.features)

    def signal_fn(
        symbols: Sequence[str], as_of: date, prices_df: pl.DataFrame, params: dict[str, Any]
    ) -> pl.DataFrame:
        features: list[Feature] = [
            instantiate_feature(
                fref.name, {**fref.params, **_matching_overrides(fref.params, params)}
            )
            for fref in feature_specs
        ]
        universe_df = pl.DataFrame({"symbol": list(symbols)})
        if universe_df.is_empty():
            return pl.DataFrame({"symbol": [], "score": []})

        reader = _PanelReader(prices_df)
        panel = compute_features(reader, features, universe_df, start=as_of, end=as_of, as_of=as_of)
        if panel.is_empty() or "symbol" not in panel.columns:
            return pl.DataFrame({"symbol": [], "score": []})

        panel = panel.filter(pl.col("symbol").is_in(list(symbols)))
        for fexpr in filter_exprs:
            panel = panel.filter(fexpr)
        if panel.is_empty():
            return pl.DataFrame({"symbol": [], "score": []})

        return panel.select(["symbol", signal_expr.alias("score")]).drop_nulls()

    return signal_fn


def _matching_overrides(feature_params: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Only pass through override keys the feature actually declares a param for.

    `StrategySpec.params` is validated only against `params`/feature `params`
    keys already present (see `spec.py::_validate_param_grid`); a top-level
    param with no matching feature param has no feature to apply to.
    """
    return {k: v for k, v in override.items() if k in feature_params}
