"""H1 — Performance, risk, cost, and capacity metrics.

Pure functions over a RunArtifact.  No I/O, no recomputation.

Annualisation uses SET trading days (~245), not the US 252.
Risk-free rate is sourced from config; every Sharpe quotes it explicitly.
All metrics are computed on the net equity curve.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import polars as pl

# Sentinel value for degenerate cases (zero trades, zero vol, short window)
_SENTINEL = float("nan")

# SET trading days per year (from docs/tasks/H1-metrics-library.md)
_DEFAULT_TRADING_DAYS = 245


@dataclass(frozen=True)
class MetricsConfig:
    """Configuration for metric computation."""

    risk_free_rate: float = 0.0175  # Thai policy rate placeholder; override in config
    trading_days_per_year: int = _DEFAULT_TRADING_DAYS
    turnover_definition: str = "one_way_over_avg_nav"


@dataclass
class CostMetrics:
    """Cost-specific metrics."""

    total_costs_thb: float = _SENTINEL
    total_costs_bps_of_avg_nav: float = _SENTINEL
    cost_fraction_of_gross_return: float = _SENTINEL
    avg_cost_per_trade_bps: float = _SENTINEL
    trades_hitting_min_commission: int = 0
    breakeven_move_bps: float = _SENTINEL
    cost_drag_on_cagr: float = _SENTINEL


@dataclass
class CapacityMetrics:
    """Capacity and practicality metrics."""

    capacity_estimate_thb: float = _SENTINEL
    avg_adv_participation_pct: float = _SENTINEL
    worst_adv_participation_pct: float = _SENTINEL
    days_with_unfilled_targets: int = 0
    avg_positions: float = _SENTINEL
    avg_cash_drag_pct: float = _SENTINEL
    lot_rounding_error_bps: float = _SENTINEL


@dataclass
class PerformanceMetrics:
    """Complete performance metrics for one run."""

    # Return and risk
    total_return: float = _SENTINEL
    cagr: float = _SENTINEL
    sharpe_ratio: float = _SENTINEL
    sortino_ratio: float = _SENTINEL
    max_drawdown: float = _SENTINEL
    max_drawdown_duration_days: int = 0
    calmar_ratio: float = _SENTINEL
    volatility_ann: float = _SENTINEL
    skewness: float = _SENTINEL
    excess_kurtosis: float = _SENTINEL
    beta_to_set: float = _SENTINEL
    correlation_to_set: float = _SENTINEL
    alpha_vs_set: float = _SENTINEL

    # Trade statistics
    num_trades: int = 0
    hit_rate: float = _SENTINEL
    avg_win: float = _SENTINEL
    avg_loss: float = _SENTINEL
    win_loss_ratio: float = _SENTINEL
    avg_holding_days: float = _SENTINEL
    largest_win: float = _SENTINEL
    largest_loss: float = _SENTINEL
    trades_per_year: float = _SENTINEL
    turnover_ann: float = _SENTINEL

    # Cost metrics
    costs: CostMetrics = field(default_factory=CostMetrics)

    # Capacity metrics
    capacity: CapacityMetrics = field(default_factory=CapacityMetrics)

    # Metadata
    risk_free_rate: float = _SENTINEL
    trading_days_per_year: int = _DEFAULT_TRADING_DAYS
    num_trading_days: int = 0

    def to_dict(self) -> dict[str, Any]:
        """Flatten to a JSON-serialisable dict, NaN → null."""
        result: dict[str, Any] = {}
        for k, v in vars(self).items():
            if isinstance(v, float) and math.isnan(v):
                result[k] = None
            elif isinstance(v, (CostMetrics, CapacityMetrics)):
                for ck, cv in vars(v).items():
                    result[f"{k}_{ck}"] = None if isinstance(cv, float) and math.isnan(cv) else cv
            else:
                result[k] = v
        return result


# ---------------------------------------------------------------------------
# Core computation
# ---------------------------------------------------------------------------


def compute_metrics(
    equity_curve: pl.DataFrame,
    blotter: pl.DataFrame,
    cfg: MetricsConfig | None = None,
    benchmark: pl.DataFrame | None = None,
) -> PerformanceMetrics:
    """Compute all metrics from a run's equity curve and blotter.

    Args:
        equity_curve: Columns: date, nav (net asset value), cash, positions_value.
        blotter: Columns: date, symbol, side, qty, fill_price, cost_thb,
                          is_filled, gross_pnl.
        cfg: Metric configuration; uses defaults if None.
        benchmark: Optional SET index equity curve with columns: date, nav.
                   Required for beta/correlation/alpha.

    Returns:
        ``PerformanceMetrics`` with all fields populated or set to the sentinel.
    """
    if cfg is None:
        cfg = MetricsConfig()

    m = PerformanceMetrics(
        risk_free_rate=cfg.risk_free_rate,
        trading_days_per_year=cfg.trading_days_per_year,
    )

    if equity_curve.is_empty():
        return m

    navs = equity_curve.sort("date")["nav"].to_list()
    m.num_trading_days = len(navs)

    if len(navs) < 2:
        return m

    # Daily returns from net equity curve
    daily_rets = [navs[i] / navs[i - 1] - 1.0 for i in range(1, len(navs))]
    m.total_return = navs[-1] / navs[0] - 1.0

    # CAGR
    years = len(daily_rets) / cfg.trading_days_per_year
    if years > 0 and navs[0] > 0:
        m.cagr = (navs[-1] / navs[0]) ** (1.0 / years) - 1.0

    # Volatility (annualised from daily)
    if len(daily_rets) >= 2:
        mean_r = sum(daily_rets) / len(daily_rets)
        var = sum((r - mean_r) ** 2 for r in daily_rets) / (len(daily_rets) - 1)
        daily_std = var ** 0.5
        m.volatility_ann = daily_std * (cfg.trading_days_per_year ** 0.5)

        # Sharpe
        daily_rf = (1.0 + cfg.risk_free_rate) ** (1.0 / cfg.trading_days_per_year) - 1.0
        excess = [r - daily_rf for r in daily_rets]
        mean_excess = sum(excess) / len(excess)
        excess_std = (sum((e - mean_excess) ** 2 for e in excess) / (len(excess) - 1)) ** 0.5
        m.sharpe_ratio = (
            (mean_excess / excess_std) * (cfg.trading_days_per_year ** 0.5)
            if excess_std > 0
            else _SENTINEL
        )

        # Sortino
        downside = [r for r in daily_rets if r < daily_rf]
        if downside:
            down_std = (sum(r ** 2 for r in downside) / len(downside)) ** 0.5
            ann_down_std = down_std * (cfg.trading_days_per_year ** 0.5)
            m.sortino_ratio = (
                (m.cagr - cfg.risk_free_rate) / ann_down_std if ann_down_std > 0 else _SENTINEL
            )
        else:
            m.sortino_ratio = _SENTINEL

        # Skewness and kurtosis
        n = len(daily_rets)
        if n >= 3:
            m3 = sum((r - mean_r) ** 3 for r in daily_rets) / n
            m.skewness = m3 / (daily_std ** 3) if daily_std > 0 else _SENTINEL
        if n >= 4:
            m4 = sum((r - mean_r) ** 4 for r in daily_rets) / n
            m.excess_kurtosis = (m4 / (daily_std ** 4) - 3.0) if daily_std > 0 else _SENTINEL

    # Max drawdown
    peak = navs[0]
    max_dd = 0.0
    max_dd_duration = 0
    current_dd_start = 0

    for i, nav in enumerate(navs):
        if nav > peak:
            peak = nav
            current_dd_start = i
        dd = (nav - peak) / peak
        if dd < max_dd:
            max_dd = dd
            max_dd_duration = i - current_dd_start

    m.max_drawdown = max_dd
    m.max_drawdown_duration_days = max_dd_duration
    m.calmar_ratio = (
        abs(m.cagr / m.max_drawdown)
        if m.max_drawdown != 0 and not math.isnan(m.cagr)
        else _SENTINEL
    )

    # Benchmark metrics
    if benchmark is not None and not benchmark.is_empty():
        bench_navs = benchmark.sort("date")["nav"].to_list()
        bench_rets = [bench_navs[i] / bench_navs[i - 1] - 1.0 for i in range(1, len(bench_navs))]
        min_len = min(len(daily_rets), len(bench_rets))
        if min_len >= 2:
            dr = daily_rets[:min_len]
            br = bench_rets[:min_len]
            mean_dr = sum(dr) / min_len
            mean_br = sum(br) / min_len
            cov = sum((dr[i] - mean_dr) * (br[i] - mean_br) for i in range(min_len)) / (min_len - 1)
            var_br = sum((b - mean_br) ** 2 for b in br) / (min_len - 1)
            std_dr = (sum((r - mean_dr) ** 2 for r in dr) / (min_len - 1)) ** 0.5
            std_br = var_br ** 0.5

            m.beta_to_set = cov / var_br if var_br > 0 else _SENTINEL
            m.correlation_to_set = (
                cov / (std_dr * std_br) if std_dr > 0 and std_br > 0 else _SENTINEL
            )

            bench_end = bench_navs[min_len] if len(bench_navs) > min_len else bench_navs[-1]
            bench_cagr_raw = bench_end / bench_navs[0]
            bench_years = min_len / cfg.trading_days_per_year
            bench_cagr = (
                bench_cagr_raw ** (1.0 / bench_years) - 1.0 if bench_years > 0 else _SENTINEL
            )
            m.alpha_vs_set = (
                m.cagr - (cfg.risk_free_rate + m.beta_to_set * (bench_cagr - cfg.risk_free_rate))
                if not math.isnan(m.beta_to_set) and not math.isnan(bench_cagr)
                else _SENTINEL
            )

    # Trade statistics
    if not blotter.is_empty() and "side" in blotter.columns:
        fills = blotter.filter(pl.col("is_filled").cast(pl.Boolean))
        m.num_trades = fills.height

        if m.num_trades > 0:
            years_for_rate = max(
                m.num_trading_days / cfg.trading_days_per_year,
                1.0 / cfg.trading_days_per_year,
            )
            m.trades_per_year = m.num_trades / years_for_rate

            # Gross P&L per trade
            if "gross_pnl" in fills.columns:
                pnls = fills["gross_pnl"].to_list()
                wins = [p for p in pnls if p is not None and p > 0]
                losses = [p for p in pnls if p is not None and p < 0]

                m.hit_rate = len(wins) / m.num_trades
                m.avg_win = sum(wins) / len(wins) if wins else _SENTINEL
                m.avg_loss = sum(losses) / len(losses) if losses else _SENTINEL
                m.win_loss_ratio = (
                    abs(m.avg_win / m.avg_loss)
                    if not math.isnan(m.avg_win) and not math.isnan(m.avg_loss) and m.avg_loss != 0
                    else _SENTINEL
                )
                m.largest_win = max(wins) if wins else _SENTINEL
                m.largest_loss = min(losses) if losses else _SENTINEL

            # Holding period
            if "holding_days" in fills.columns:
                hp = [h for h in fills["holding_days"].to_list() if h is not None]
                m.avg_holding_days = sum(hp) / len(hp) if hp else _SENTINEL

            # Turnover
            if (
                "nav" in equity_curve.columns
                and "fill_price" in fills.columns
                and "qty" in fills.columns
            ):
                avg_nav = sum(navs) / len(navs)
                traded_value = (fills["fill_price"] * fills["qty"].abs()).sum()
                m.turnover_ann = (
                    (traded_value / avg_nav) / years_for_rate
                    if avg_nav > 0 and traded_value is not None
                    else _SENTINEL
                )

    # Cost metrics
    m.costs = _compute_cost_metrics(blotter, navs, m)

    # Capacity metrics
    m.capacity = _compute_capacity_metrics(blotter, equity_curve)

    return m


def _compute_cost_metrics(
    blotter: pl.DataFrame,
    navs: list[float],
    m: PerformanceMetrics,
) -> CostMetrics:
    c = CostMetrics()
    if blotter.is_empty() or "cost_thb" not in blotter.columns:
        return c

    fills = (
        blotter.filter(pl.col("is_filled").cast(pl.Boolean))
        if "is_filled" in blotter.columns
        else blotter
    )
    if fills.is_empty():
        return c

    total_cost = fills["cost_thb"].sum()
    c.total_costs_thb = float(total_cost) if total_cost is not None else _SENTINEL

    avg_nav = sum(navs) / len(navs) if navs else 0
    if avg_nav > 0 and not math.isnan(c.total_costs_thb):
        c.total_costs_bps_of_avg_nav = (c.total_costs_thb / avg_nav) * 10_000

    # Gross return (before costs)
    if not math.isnan(m.cagr) and not math.isnan(c.total_costs_thb):
        gross_return_thb = navs[-1] - navs[0] + c.total_costs_thb if navs else 0
        c.cost_fraction_of_gross_return = (
            c.total_costs_thb / gross_return_thb
            if gross_return_thb != 0
            else _SENTINEL
        )

    if m.num_trades > 0 and not math.isnan(c.total_costs_thb):
        c.avg_cost_per_trade_bps = _SENTINEL  # needs notional per trade to compute bps

    if "hit_min_commission" in fills.columns:
        c.trades_hitting_min_commission = fills.filter(pl.col("hit_min_commission")).height

    # Cost drag: gross CAGR minus net CAGR
    if not math.isnan(m.cagr) and navs:
        gross_final = (
            navs[-1] + c.total_costs_thb if not math.isnan(c.total_costs_thb) else _SENTINEL
        )
        if not math.isnan(gross_final) and navs[0] > 0:
            years = len(navs) / m.trading_days_per_year
            gross_cagr = (gross_final / navs[0]) ** (1.0 / years) - 1.0 if years > 0 else _SENTINEL
            c.cost_drag_on_cagr = (gross_cagr - m.cagr) if not math.isnan(gross_cagr) else _SENTINEL

    return c


def _compute_capacity_metrics(
    blotter: pl.DataFrame,
    equity_curve: pl.DataFrame,
) -> CapacityMetrics:
    cap = CapacityMetrics()

    if "unfilled" in blotter.columns:
        cap.days_with_unfilled_targets = int(blotter.filter(pl.col("unfilled")).height)

    if "positions_value" in equity_curve.columns and "cash" in equity_curve.columns:
        nav = equity_curve["nav"].to_list()
        cash = equity_curve["cash"].to_list()
        if nav and cash:
            avg_nav = sum(nav) / len(nav)
            cash_vals = [c for c in cash if c is not None]
            avg_cash = sum(cash_vals) / len(cash_vals)
            cap.avg_cash_drag_pct = avg_cash / avg_nav if avg_nav > 0 else _SENTINEL

    return cap
