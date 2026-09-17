"""Golden tests for the performance metrics library (H1 acceptance criteria).

Uses a 250-day fixture equity curve with hand-computable expected values.
"""

from __future__ import annotations

import math
from datetime import date, timedelta

import polars as pl
import pytest

from mqf.reporting.metrics import MetricsConfig, compute_metrics


def _make_equity_curve(
    n_days: int = 250,
    initial_nav: float = 50_000.0,
    daily_return: float = 0.001,
) -> pl.DataFrame:
    """Geometric daily return equity curve."""
    base = date(2022, 1, 3)
    navs = [initial_nav * (1 + daily_return) ** i for i in range(n_days)]
    return pl.DataFrame({
        "date": [base + timedelta(days=i) for i in range(n_days)],
        "nav": navs,
        "cash": [initial_nav * 0.05] * n_days,
        "positions_value": [nav * 0.95 for nav in navs],
    })


def _make_flat_equity_curve(n_days: int = 250, nav: float = 50_000.0) -> pl.DataFrame:
    base = date(2022, 1, 3)
    return pl.DataFrame({
        "date": [base + timedelta(days=i) for i in range(n_days)],
        "nav": [nav] * n_days,
        "cash": [nav * 0.10] * n_days,
        "positions_value": [nav * 0.90] * n_days,
    })


def _make_blotter(n_trades: int = 20) -> pl.DataFrame:
    base = date(2022, 1, 10)
    records = []
    for i in range(n_trades):
        pnl = 500.0 if i % 3 != 0 else -200.0
        records.append({
            "date": base + timedelta(days=i * 5),
            "symbol": f"S{i % 5}",
            "side": "buy" if i % 2 == 0 else "sell",
            "qty": 100,
            "fill_price": 100.0,
            "cost_thb": 150.0,
            "is_filled": True,
            "gross_pnl": pnl,
        })
    return pl.DataFrame(records)


@pytest.mark.golden
def test_cagr_correct_for_constant_return() -> None:
    """10bps/day for 246 nav points (= 245 daily returns = 1 SET trading year) → CAGR = total_return."""
    # n_days=246 gives 246 nav points → 245 daily-return intervals → exactly 1 year.
    curve = _make_equity_curve(n_days=246, daily_return=0.001)
    cfg = MetricsConfig(trading_days_per_year=245)
    m = compute_metrics(curve, pl.DataFrame(), cfg)

    # 245 daily returns of 0.1% → total return = 1.001^245 - 1, CAGR = total_return (1 year)
    nav_end = 50_000 * (1.001 ** 245)
    expected_total_return = nav_end / 50_000 - 1.0

    assert abs(m.total_return - expected_total_return) < 1e-4
    # CAGR over exactly 1 year = total return
    assert abs(m.cagr - expected_total_return) < 1e-3


@pytest.mark.golden
def test_sharpe_uses_set_trading_days() -> None:
    """Sharpe computation must use SET trading days (245), not 252."""
    curve = _make_equity_curve(n_days=245, daily_return=0.001)
    cfg_set = MetricsConfig(trading_days_per_year=245, risk_free_rate=0.0)
    cfg_us = MetricsConfig(trading_days_per_year=252, risk_free_rate=0.0)

    m_set = compute_metrics(curve, pl.DataFrame(), cfg_set)
    m_us = compute_metrics(curve, pl.DataFrame(), cfg_us)

    # With 0 risk-free rate, Sharpe ~ mean_return / std * sqrt(T)
    # Different T means different Sharpe
    assert not math.isnan(m_set.sharpe_ratio)
    assert not math.isnan(m_us.sharpe_ratio)
    assert m_set.sharpe_ratio != m_us.sharpe_ratio, (
        "Sharpe should differ when trading_days_per_year differs"
    )


@pytest.mark.golden
def test_max_drawdown_on_known_pattern() -> None:
    """Drawdown of 10% then recovery — max_drawdown must be -0.10."""
    base = date(2022, 1, 3)
    navs = [100.0] * 50 + [90.0] * 50 + [100.0] * 50
    curve = pl.DataFrame({
        "date": [base + timedelta(days=i) for i in range(150)],
        "nav": navs,
        "cash": [5.0] * 150,
        "positions_value": [95.0] * 150,
    })
    m = compute_metrics(curve, pl.DataFrame())
    assert abs(m.max_drawdown - (-0.10)) < 1e-9, (
        f"Expected max_drawdown=-0.10, got {m.max_drawdown}"
    )


@pytest.mark.golden
def test_zero_trades_returns_sentinels_not_errors() -> None:
    """Degenerate case: no trades — must return sentinels, not raise."""
    curve = _make_equity_curve(n_days=245)
    m = compute_metrics(curve, pl.DataFrame())
    assert m.num_trades == 0
    assert not math.isnan(m.cagr), "CAGR should still be computable with no trades"
    assert not math.isnan(m.sharpe_ratio), "Sharpe should still be computable"


@pytest.mark.golden
def test_zero_volatility_returns_sentinel_sharpe() -> None:
    """A flat equity curve has zero volatility → Sharpe sentinel (not divide-by-zero)."""
    curve = _make_flat_equity_curve(n_days=245)
    m = compute_metrics(curve, pl.DataFrame())
    # Zero vol: Sharpe should be sentinel (NaN) or handled gracefully
    assert math.isnan(m.sharpe_ratio) or m.sharpe_ratio is None or m.sharpe_ratio == 0.0


@pytest.mark.golden
def test_cost_fraction_of_gross_return() -> None:
    """cost_fraction_of_gross_return: costs / gross return."""
    base = date(2022, 1, 3)
    navs = [50_000.0 * (1.001 ** i) for i in range(245)]
    curve = pl.DataFrame({
        "date": [base + timedelta(days=i) for i in range(245)],
        "nav": navs,
        "cash": [500.0] * 245,
        "positions_value": [nav - 500 for nav in navs],
    })
    # Total cost = 300 THB exactly
    blotter = pl.DataFrame({
        "date": [base + timedelta(days=10)],
        "symbol": ["S1"],
        "side": ["buy"],
        "qty": [100],
        "fill_price": [100.0],
        "cost_thb": [300.0],
        "is_filled": [True],
        "gross_pnl": [500.0],
    })
    m = compute_metrics(curve, blotter)
    gross_return_thb = navs[-1] - navs[0] + 300.0
    expected_fraction = 300.0 / gross_return_thb
    assert not math.isnan(m.costs.cost_fraction_of_gross_return)
    assert abs(m.costs.cost_fraction_of_gross_return - expected_fraction) < 1e-6


@pytest.mark.golden
def test_hit_rate_computed_from_blotter() -> None:
    blotter = _make_blotter(n_trades=21)  # 21 trades: 14 wins (i%3!=0), 7 losses
    curve = _make_equity_curve(n_days=245)
    m = compute_metrics(curve, blotter)
    # 14 out of 21 trades are wins (indices 0..20 where i%3==0: 0,3,6,9,12,15,18 = 7 losses)
    expected_hit_rate = 14.0 / 21.0
    assert not math.isnan(m.hit_rate)
    assert abs(m.hit_rate - expected_hit_rate) < 1e-9


@pytest.mark.golden
def test_single_year_window_computes() -> None:
    """A sub-one-year window must return a CAGR, not raise."""
    curve = _make_equity_curve(n_days=100)
    m = compute_metrics(curve, pl.DataFrame())
    assert not math.isnan(m.cagr)
    assert not math.isnan(m.sharpe_ratio)
