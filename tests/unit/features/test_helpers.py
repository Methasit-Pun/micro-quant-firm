"""Unit tests for the sanctioned rolling-window helpers (D1 acceptance criteria)."""

from __future__ import annotations

import polars as pl
import pytest

from mqf.features.helpers import (
    pct_change,
    rolling_mean,
    rolling_std,
    rolling_sum,
    rolling_zscore,
    zscore_cross_section,
)


def test_rolling_mean_correct() -> None:
    s = pl.Series([1.0, 2.0, 3.0, 4.0, 5.0])
    result = rolling_mean(s, 3)
    # First two values are null (min_periods=window by default)
    assert result[0] is None
    assert result[1] is None
    assert abs(result[2] - 2.0) < 1e-9
    assert abs(result[3] - 3.0) < 1e-9
    assert abs(result[4] - 4.0) < 1e-9


def test_rolling_std_correct() -> None:
    s = pl.Series([1.0, 2.0, 3.0, 4.0, 5.0])
    result = rolling_std(s, 3)
    import math
    assert result[0] is None
    assert result[1] is None
    assert abs(result[2] - 1.0) < 1e-9  # std([1,2,3]) ddof=1 = 1.0


def test_rolling_sum_correct() -> None:
    s = pl.Series([1.0, 2.0, 3.0, 4.0, 5.0])
    result = rolling_sum(s, 3)
    assert result[0] is None
    assert result[1] is None
    assert abs(result[2] - 6.0) < 1e-9
    assert abs(result[3] - 9.0) < 1e-9


def test_pct_change_positive_periods() -> None:
    s = pl.Series([100.0, 110.0, 121.0])
    result = pct_change(s, 1)
    assert result[0] is None
    assert abs(result[1] - 0.10) < 1e-9
    assert abs(result[2] - 0.10) < 1e-9


def test_pct_change_multi_period() -> None:
    s = pl.Series([100.0, 110.0, 121.0])
    result = pct_change(s, 2)
    assert result[0] is None
    assert result[1] is None
    assert abs(result[2] - 0.21) < 1e-9


def test_pct_change_negative_periods_raises() -> None:
    s = pl.Series([1.0, 2.0, 3.0])
    with pytest.raises(ValueError, match="positive"):
        pct_change(s, -1)


def test_pct_change_zero_period_raises() -> None:
    s = pl.Series([1.0, 2.0, 3.0])
    with pytest.raises(ValueError, match="positive"):
        pct_change(s, 0)


def test_rolling_zscore_matches_manual() -> None:
    s = pl.Series([1.0, 2.0, 3.0, 4.0, 5.0])
    result = rolling_zscore(s, 3)
    # At index 4: values=[3,4,5], mean=4, std=1, z=(5-4)/1=1
    assert result[0] is None
    assert result[1] is None
    assert abs(result[4] - 1.0) < 1e-9


def test_zscore_cross_section_per_date() -> None:
    df = pl.DataFrame({
        "date": [1, 1, 1, 2, 2, 2],
        "symbol": ["A", "B", "C", "A", "B", "C"],
        "val": [1.0, 2.0, 3.0, 10.0, 20.0, 30.0],
    })
    result = zscore_cross_section(df, "val", date_col="date")
    # Cross-sectional: z of [1,2,3] on date=1, [10,20,30] on date=2
    # Both should have same shape of z scores
    z_date1 = result.filter(pl.col("date") == 1)["val_cs_z"].to_list()
    z_date2 = result.filter(pl.col("date") == 2)["val_cs_z"].to_list()
    assert abs(z_date1[2] - z_date2[2]) < 1e-9  # Both are z of top value in group


def test_rolling_mean_min_samples_override() -> None:
    s = pl.Series([1.0, 2.0, 3.0, 4.0])
    result = rolling_mean(s, 3, min_samples=1)
    assert result[0] is not None
    assert abs(result[0] - 1.0) < 1e-9
