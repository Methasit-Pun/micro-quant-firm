"""Unit tests for the safe expression parser (D4 acceptance criteria).

No eval must appear anywhere in the codebase.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from mqf.strategy.expression import ExpressionError, validate_expression


_NAMES = frozenset({"rev_z_21", "adv_20", "vol_63", "foreign_net_z_60"})


def test_valid_arithmetic_expression() -> None:
    tree = validate_expression("-1 * rev_z_21", _NAMES)
    assert tree is not None


def test_valid_comparison_filter() -> None:
    tree = validate_expression("adv_20 > 10000000", _NAMES)
    assert tree is not None


def test_valid_boolean_filter() -> None:
    tree = validate_expression("adv_20 > 1000 and vol_63 < 0.5", _NAMES)
    assert tree is not None


def test_valid_allowed_function() -> None:
    tree = validate_expression("abs(rev_z_21)", _NAMES)
    assert tree is not None


def test_valid_rank_function() -> None:
    tree = validate_expression("rank(rev_z_21)", _NAMES)
    assert tree is not None


def test_valid_zscore_function() -> None:
    tree = validate_expression("zscore(adv_20)", _NAMES)
    assert tree is not None


def test_undeclared_name_raises() -> None:
    with pytest.raises(ExpressionError, match="ghost_feature"):
        validate_expression("ghost_feature * 2", _NAMES)


def test_disallowed_function_raises() -> None:
    with pytest.raises(ExpressionError, match="open"):
        validate_expression("open(rev_z_21)", _NAMES)


def test_eval_in_expression_would_be_disallowed() -> None:
    with pytest.raises(ExpressionError):
        validate_expression("eval('__import__(os)')", _NAMES)


def test_attribute_access_raises() -> None:
    with pytest.raises(ExpressionError, match="attribute"):
        validate_expression("rev_z_21.something", _NAMES)


def test_import_in_expression_raises() -> None:
    with pytest.raises(ExpressionError):
        validate_expression("__import__('os')", _NAMES)


def test_subscript_access_raises() -> None:
    with pytest.raises(ExpressionError, match="subscript"):
        validate_expression("rev_z_21[0]", _NAMES)


def test_string_constant_raises() -> None:
    with pytest.raises(ExpressionError, match="non-numeric"):
        validate_expression("'drop table'", _NAMES)


def test_syntax_error_raises_expression_error() -> None:
    with pytest.raises(ExpressionError, match="syntax"):
        validate_expression("rev_z_21 >>>", _NAMES)


def test_no_eval_in_codebase() -> None:
    """eval must not appear anywhere in src/mqf/. (D4 acceptance criteria)"""
    src_root = Path(__file__).resolve().parents[3] / "src" / "mqf"
    pattern = re.compile(r"\beval\s*\(")

    violations: list[str] = []
    for py_file in src_root.rglob("*.py"):
        text = py_file.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            if pattern.search(line) and "# noqa" not in line:
                violations.append(
                    f"{py_file.relative_to(src_root)}:{lineno}: {line.strip()}"
                )

    assert not violations, (
        "eval() found in source — the expression parser must use ast.parse, never eval:\n"
        + "\n".join(violations)
    )
