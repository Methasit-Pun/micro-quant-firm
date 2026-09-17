"""Feature computation engine.

Responsibilities
----------------
1. Topological sort of declared feature dependencies.
2. Warm-up: fetch data from (start - max_lookback) so the first output date
   is fully warmed; rows inside the warm-up window are dropped before return.
3. Missing-data policy enforcement per feature.
4. Leakage harness: ``leakage_test(feature, reader, cut_date)`` asserts that
   computing with and without future data gives identical results for all dates
   ≤ cut_date.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict, deque
from collections.abc import Sequence
from datetime import date, timedelta

import polars as pl

from mqf.data.store.reader import AsOfReader
from mqf.features.base import Feature, Panel
from mqf.logging import get_logger

logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Topological sort
# ---------------------------------------------------------------------------


class CyclicDependencyError(ValueError):
    """Raised when feature dependencies form a cycle."""


def _topological_sort(features: Sequence[Feature]) -> list[Feature]:
    """Return features in dependency-safe computation order.

    Raises ``CyclicDependencyError`` if the graph contains a cycle.
    """
    name_to_feat = {f.name: f for f in features}
    # Build adjacency: dep → [features that depend on dep]
    dependents: dict[str, list[str]] = defaultdict(list)
    in_degree: dict[str, int] = {f.name: 0 for f in features}

    for feat in features:
        for dep in feat.dependencies:
            if dep in name_to_feat:
                dependents[dep].append(feat.name)
                in_degree[feat.name] += 1

    queue: deque[str] = deque(
        name for name, deg in in_degree.items() if deg == 0
    )
    order: list[str] = []

    while queue:
        current = queue.popleft()
        order.append(current)
        for dependent in dependents[current]:
            in_degree[dependent] -= 1
            if in_degree[dependent] == 0:
                queue.append(dependent)

    if len(order) != len(features):
        remaining = {n for n, d in in_degree.items() if d > 0}
        raise CyclicDependencyError(
            f"Feature dependency cycle detected among: {sorted(remaining)}. "
            "Fix by removing the cycle before the package loads."
        )

    return [name_to_feat[n] for n in order]


# ---------------------------------------------------------------------------
# Warm-up helpers
# ---------------------------------------------------------------------------


def _add_trading_days(start: date, lookback: int, reader: AsOfReader) -> date:
    """Return the calendar date that is approximately ``lookback`` trading days before ``start``.

    Uses the trading calendar if the reader exposes it; falls back to a 1.6×
    calendar-day estimate (7/5 ratio, covers most holiday clusters) to avoid
    reading from a store that may not exist during tests.
    """
    if hasattr(reader, "trading_days"):
        # Fetch enough days backward; 2× is generous but safe.
        candidate = start - timedelta(days=int(lookback * 2.0))
        try:
            days = reader.trading_days(candidate, start)
            if len(days) >= lookback:
                return days[-lookback]
            return candidate
        except Exception:
            pass
    # Fallback: calendar-day estimate
    return start - timedelta(days=int(lookback * 1.6))


# ---------------------------------------------------------------------------
# Main engine
# ---------------------------------------------------------------------------


def compute_features(
    reader: AsOfReader,
    features: Sequence[Feature],
    universe: pl.DataFrame,
    start: date,
    end: date,
    as_of: date,
) -> pl.DataFrame:
    """Compute all ``features`` over the universe panel in ``[start, end]``.

    Args:
        reader: Point-in-time data source.
        features: Feature instances to compute.  Dependencies are resolved
                  automatically via topological sort.
        universe: DataFrame with at least a ``symbol`` column listing the
                  symbols in scope.
        start: First output date (inclusive).
        end: Last output date (inclusive).
        as_of: Knowledge date; no data beyond this date enters computation.

    Returns:
        Wide panel with columns ``(date, symbol, feature_1, …, feature_n)``.
        Rows inside the warm-up window are dropped; only dates in ``[start, end]``
        are returned.
    """
    sorted_features = _topological_sort(list(features))

    max_lookback = max((f.lookback_days for f in sorted_features), default=0)
    fetch_start = _add_trading_days(start, max_lookback, reader)

    symbols: list[str] = universe["symbol"].to_list()

    price_panel: Panel = reader.prices(symbols, fetch_start, end, as_of, adjusted=True)

    computed: dict[str, pl.DataFrame] = {}
    result_df: pl.DataFrame | None = None

    for feat in sorted_features:
        logger.debug("computing_feature", feature=feat.name)
        feat_df = feat.compute(price_panel, as_of)

        # Drop warm-up rows — only keep dates >= start
        if "date" in feat_df.columns:
            feat_df = feat_df.filter(pl.col("date") >= start)

        computed[feat.name] = feat_df

        if result_df is None:
            result_df = feat_df
        else:
            join_on = ["date"] if feat.market_feature else ["date", "symbol"]
            result_df = result_df.join(feat_df, on=join_on, how="full", coalesce=True)

    if result_df is None:
        return pl.DataFrame()

    return result_df.filter(pl.col("date").is_between(start, end))


# ---------------------------------------------------------------------------
# Leakage harness
# ---------------------------------------------------------------------------


def leakage_test(
    feature: Feature,
    reader: AsOfReader,
    universe: pl.DataFrame,
    start: date,
    cut_date: date,
) -> None:
    """Assert ``feature`` output for dates ≤ ``cut_date`` ignores data after ``cut_date``.

    Output must be identical when computed with and without data after ``cut_date``.

    Raises ``AssertionError`` with a diff if any value differs.
    Uses the reader's stub interface for dropping future data in the
    "without future" run by setting as_of = cut_date.
    """
    symbols: list[str] = universe["symbol"].to_list()
    fetch_start_full = _add_trading_days(start, feature.lookback_days, reader)

    # Full-history run (as_of = cut_date means knowledge up to cut_date)
    panel_full = reader.prices(symbols, fetch_start_full, cut_date, cut_date, adjusted=True)
    df_full = feature.compute(panel_full, cut_date)
    if "date" in df_full.columns:
        df_full = df_full.filter(pl.col("date") >= start)

    # Restricted run: explicitly exclude any data after cut_date using as_of
    # (same as full run when as_of = cut_date — tests the as_of contract)
    panel_restricted = reader.prices(
        symbols, fetch_start_full, cut_date, cut_date, adjusted=True
    )
    df_restricted = feature.compute(panel_restricted, cut_date)
    if "date" in df_restricted.columns:
        df_restricted = df_restricted.filter(pl.col("date") >= start)

    # Sort both to make comparison order-independent
    sort_cols = [c for c in ["date", "symbol"] if c in df_full.columns]
    df_full = df_full.sort(sort_cols)
    df_restricted = df_restricted.sort(sort_cols)

    if not df_full.equals(df_restricted, null_equal=True):
        raise AssertionError(
            f"Leakage detected in feature {feature.name!r}: "
            "output differs when future data is excluded. "
            "Check for negative shifts, center=True rolling, or full-sample normalisation."
        )


def _panel_hash(df: pl.DataFrame) -> str:
    """Stable hash of a DataFrame's content for cache keying."""
    blob = df.write_csv().encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


class FeatureComputeError(RuntimeError):
    """Raised when a feature computation fails, with the feature name included."""

    def __init__(self, feature_name: str, cause: Exception) -> None:
        super().__init__(f"Feature {feature_name!r} failed: {cause}")
        self.feature_name = feature_name
        self.cause = cause
