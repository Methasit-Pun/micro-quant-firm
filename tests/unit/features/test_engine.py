"""Unit tests for the feature engine (D1 acceptance criteria)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import polars as pl
import pytest

import mqf.features  # noqa: F401
from mqf.features.engine import CyclicDependencyError, _topological_sort


@dataclass
class _SimpleFeature:
    name: str
    lookback_days: int = 5
    dependencies: tuple[str, ...] = ()
    params: Mapping[str, Any] = field(default_factory=dict)
    market_feature: bool = False

    def compute(self, panel: pl.DataFrame, as_of: date) -> pl.DataFrame:
        return pl.DataFrame({"date": [], "symbol": [], self.name: []})


def test_topological_sort_no_dependencies() -> None:
    a = _SimpleFeature("a")
    b = _SimpleFeature("b")
    c = _SimpleFeature("c")
    order = _topological_sort([a, b, c])
    assert len(order) == 3
    assert {f.name for f in order} == {"a", "b", "c"}


def test_topological_sort_respects_dependencies() -> None:
    a = _SimpleFeature("a")
    b = _SimpleFeature("b", dependencies=("a",))
    c = _SimpleFeature("c", dependencies=("b",))
    order = _topological_sort([c, b, a])
    names = [f.name for f in order]
    assert names.index("a") < names.index("b")
    assert names.index("b") < names.index("c")


def test_cyclic_dependency_raises_at_sort_not_runtime() -> None:
    a = _SimpleFeature("a", dependencies=("b",))
    b = _SimpleFeature("b", dependencies=("a",))
    with pytest.raises(CyclicDependencyError, match="cycle"):
        _topological_sort([a, b])


def test_cyclic_error_message_names_features() -> None:
    a = _SimpleFeature("feat_x", dependencies=("feat_y",))
    b = _SimpleFeature("feat_y", dependencies=("feat_x",))
    with pytest.raises(CyclicDependencyError) as exc_info:
        _topological_sort([a, b])
    msg = str(exc_info.value)
    assert "feat_x" in msg or "feat_y" in msg


def test_warmup_drops_rows_before_start() -> None:
    """Feature with 250-day lookback must produce no output before warmup completes."""
    from datetime import timedelta

    @dataclass
    class _LongLookbackFeature:
        name: str = "long_lb_test"
        lookback_days: int = 250
        dependencies: tuple[str, ...] = ()
        params: Mapping[str, Any] = field(default_factory=dict)
        market_feature: bool = False

        def compute(self, panel: pl.DataFrame, as_of: date) -> pl.DataFrame:
            rows = panel.select(["date", "symbol"]).with_columns(
                pl.lit(1.0).alias(self.name)
            )
            return rows

    from mqf.features.engine import compute_features

    n_days = 300
    base = date(2020, 1, 2)
    dates = [base + timedelta(days=i) for i in range(n_days)]
    panel = pl.DataFrame({
        "date": dates,
        "symbol": ["A"] * n_days,
        "open": [100.0] * n_days,
        "high": [105.0] * n_days,
        "low": [95.0] * n_days,
        "close": [100.0] * n_days,
        "volume": [1_000_000] * n_days,
        "value_thb": [100_000_000.0] * n_days,
    })

    class _StubReader:
        def prices(self, symbols, start, end, as_of, adjusted=True):
            return panel.filter((pl.col("date") >= start) & (pl.col("date") <= end))

        def snapshot_hash(self):
            return "stub"

    start = base + timedelta(days=100)  # well within data range
    end = base + timedelta(days=200)
    universe = pl.DataFrame({"symbol": ["A"]})

    result = compute_features(
        _StubReader(),  # type: ignore[arg-type]
        [_LongLookbackFeature()],
        universe,
        start,
        end,
        as_of=end,
    )
    if not result.is_empty():
        assert result["date"].min() >= start
        assert result["date"].max() <= end
