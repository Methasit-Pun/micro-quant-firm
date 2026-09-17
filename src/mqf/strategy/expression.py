"""Safe expression parser for StrategySpec signal and filter expressions.

Uses Python's ast module to parse expressions into an AST and walks the tree
to ensure only declared feature names, numeric literals, arithmetic,
comparisons, boolean operators, and an allow-listed function set are used.

No eval — ever.  An expression that references an undeclared name or calls a
function outside the allow list fails at load time with a clear error.
"""

from __future__ import annotations

import ast
from typing import Any


# Functions allowed in signal.expression and signal.filters
_ALLOWED_FUNCTIONS: frozenset[str] = frozenset(
    {"rank", "zscore", "clip", "abs", "log"}
)

_ALLOWED_BINOPS: tuple[type[ast.operator], ...] = (
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.Div,
    ast.FloorDiv,
    ast.Mod,
    ast.Pow,
)

_ALLOWED_CMPOPS: tuple[type[ast.cmpop], ...] = (
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
    ast.Eq,
    ast.NotEq,
)

_ALLOWED_BOOLOPS: tuple[type[ast.boolop], ...] = (
    ast.And,
    ast.Or,
)


class ExpressionError(ValueError):
    """Raised when an expression fails validation."""


class _ExpressionValidator(ast.NodeVisitor):
    """Walk the AST and raise ExpressionError on any disallowed construct."""

    def __init__(self, declared_names: frozenset[str], expr_source: str) -> None:
        self._declared = declared_names
        self._source = expr_source

    def visit_Name(self, node: ast.Name) -> None:
        # Allow declared feature names AND allowed function names (visited as ast.Name
        # nodes when they appear as callee in ast.Call — the call site visitor handles
        # the function-name check; here we only block undeclared non-function names).
        if node.id not in self._declared and node.id not in _ALLOWED_FUNCTIONS:
            raise ExpressionError(
                f"Expression {self._source!r} references undeclared name {node.id!r}. "
                f"Declared names: {sorted(self._declared)}"
            )

    def visit_Call(self, node: ast.Call) -> None:
        if not isinstance(node.func, ast.Name):
            raise ExpressionError(
                f"Expression {self._source!r} contains a method call or attribute access, "
                "which is not allowed."
            )
        if node.func.id not in _ALLOWED_FUNCTIONS:
            raise ExpressionError(
                f"Expression {self._source!r} calls {node.func.id!r}, "
                f"which is not in the allowed function set {sorted(_ALLOWED_FUNCTIONS)}."
            )
        self.generic_visit(node)

    def visit_BinOp(self, node: ast.BinOp) -> None:
        if not isinstance(node.op, _ALLOWED_BINOPS):
            raise ExpressionError(
                f"Expression {self._source!r} uses a disallowed binary operator "
                f"{type(node.op).__name__!r}."
            )
        self.generic_visit(node)

    def visit_UnaryOp(self, node: ast.UnaryOp) -> None:
        if not isinstance(node.op, (ast.UAdd, ast.USub, ast.Not)):
            raise ExpressionError(
                f"Expression {self._source!r} uses a disallowed unary operator "
                f"{type(node.op).__name__!r}."
            )
        self.generic_visit(node)

    def visit_Compare(self, node: ast.Compare) -> None:
        for op in node.ops:
            if not isinstance(op, _ALLOWED_CMPOPS):
                raise ExpressionError(
                    f"Expression {self._source!r} uses a disallowed comparison operator "
                    f"{type(op).__name__!r}."
                )
        self.generic_visit(node)

    def visit_BoolOp(self, node: ast.BoolOp) -> None:
        if not isinstance(node.op, _ALLOWED_BOOLOPS):
            raise ExpressionError(
                f"Expression {self._source!r} uses a disallowed boolean operator "
                f"{type(node.op).__name__!r}."
            )
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if not isinstance(node.value, (int, float, bool)):
            raise ExpressionError(
                f"Expression {self._source!r} contains a non-numeric constant {node.value!r}. "
                "Only numeric literals are allowed."
            )

    def visit_Attribute(self, node: ast.Attribute) -> None:
        raise ExpressionError(
            f"Expression {self._source!r} contains attribute access ({node.attr!r}), "
            "which is not allowed."
        )

    def visit_Subscript(self, node: ast.Subscript) -> None:
        raise ExpressionError(
            f"Expression {self._source!r} contains subscript access, which is not allowed."
        )

    def visit_Import(self, node: ast.Import) -> None:
        raise ExpressionError(f"Expression {self._source!r} contains an import statement.")

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        raise ExpressionError(f"Expression {self._source!r} contains an import statement.")


def validate_expression(
    expression: str,
    declared_names: frozenset[str],
) -> ast.Expression:
    """Parse and validate ``expression`` against ``declared_names``.

    Args:
        expression: The signal expression or filter string.
        declared_names: Feature names (and any other allowed names) that may
                        appear in the expression.

    Returns:
        The parsed ``ast.Expression`` node.

    Raises:
        ExpressionError: If the expression is syntactically invalid or references
                         undeclared names / disallowed constructs.
    """
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise ExpressionError(
            f"Expression {expression!r} has a syntax error: {exc}"
        ) from exc

    validator = _ExpressionValidator(declared_names, expression)
    validator.visit(tree)
    return tree


def parse_expressions(
    signal_expression: str,
    filters: list[str],
    declared_feature_names: frozenset[str],
) -> tuple[ast.Expression, list[ast.Expression]]:
    """Validate and parse the signal expression and all filter expressions.

    Returns parsed AST nodes (for display/debugging; actual evaluation in the
    backtest engine uses safe numeric frame operations, not eval).
    """
    signal_ast = validate_expression(signal_expression, declared_feature_names)
    filter_asts = [validate_expression(f, declared_feature_names) for f in filters]
    return signal_ast, filter_asts
