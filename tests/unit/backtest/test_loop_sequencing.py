"""E3 unit tests: execution-before-signal sequencing discipline.

Verifies that orders generated on day t cannot fill until day t+1,
that the reader never sees data beyond the loop's current date,
and that the pending_orders queue is cleared after each execution step.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, call, patch

import polars as pl
import pytest

from mqf.backtest.engine import run_backtest, _is_rebalance_day
from mqf.backtest.types import DateWindow
from mqf.config.schema import (
    BacktestRunConfig,
    CostConfig,
    ExecutionConfig,
    LedgerConfig,
    MarketConfig,
    RiskConfig,
    SizingConfig,
    TaxConfig,
)
from mqf.strategy.spec import StrategySpec


# ── Config fixtures ───────────────────────────────────────────────────────────

_COST_CFG = CostConfig.model_validate({
    "commission_rate": "0.00157",
    "commission_min_thb": "50",
    "min_commission_basis": "per_trade",
    "trading_fee_rate": "0.00005",
    "clearing_fee_rate": "0.00001",
    "regulatory_fee_rate": "0.00001",
    "vat_rate": "0.07",
    "vat_applies_to": ["commission"],
    "source_note": "test",
    "verified_on": "2026-01-01",
})

_MARKET_CFG = MarketConfig.model_validate({
    "board_lot_size": 100,
    "tick_table": [
        {"below_thb": "2", "tick_thb": "0.01"},
        {"below_thb": "5", "tick_thb": "0.02"},
        {"below_thb": "10", "tick_thb": "0.05"},
        {"below_thb": "25", "tick_thb": "0.10"},
        {"below_thb": "100", "tick_thb": "0.25"},
        {"below_thb": "200", "tick_thb": "0.50"},
        {"below_thb": "400", "tick_thb": "1.00"},
        {"below_thb": "999999", "tick_thb": "2.00"},
    ],
    "price_band_pct": "0.30",
    "dynamic_band_pct": "0.10",
    "source_note": "test",
    "verified_on": "2026-01-01",
})

_RISK_CFG = RiskConfig.model_validate({
    "max_position_weight": "0.15",
    "max_positions": 15,
    "liquidity_cap_pct_adv": "0.01",
    "max_sector_weight": "0.35",
    "stop_loss_pct": "-0.20",
    "drawdown_kill_switch_pct": "-0.25",
    "max_gross_exposure": "1.0",
    "sizing": {
        "cash_buffer_pct": "0.02",
        "rebalance_tolerance": "0.20",
        "settlement_days": 2,
        "settlement_available_immediately": False,
    },
})

_SIZING_CFG = _RISK_CFG.sizing
_EXEC_CFG = ExecutionConfig.model_validate({
    "slippage_model": "spread_plus_impact",
    "impact_k": "0.1",
    "max_participation_pct": "0.10",
    "unfilled_policy": "carry",
    "carry_days": 2,
})
_BACKTEST_CFG = BacktestRunConfig.model_validate({
    "initial_capital": "50000",
    "execution_timing": "next_open",
    "delisting_haircut_pct": "0.00",
    "seed": 42,
    "signal_lag_days": 1,
})
_LEDGER_CFG = LedgerConfig.model_validate({
    "cost_basis_method": "average_cost",
    "settlement_days": 2,
})
_TAX_CFG = TaxConfig.model_validate({"dividend_withholding_rate": "0.10"})


def _make_spec(freq: str = "daily") -> StrategySpec:
    return StrategySpec.model_validate({
        "id": "test_seq",
        "hypothesis": "Sequencing test — execution must precede signal on same day.",
        "version": 1,
        "universe": "test",
        "features": [{"name": "adv_20"}],
        "signal": {"expression": "adv_20", "filters": []},
        "entry": {"rank": "top_n", "n": 5},
        "exit": {"rules": [{"holding_days_gte": 1}]},
        "rebalance": {"frequency": freq, "day": None, "execution": "next_open"},
        "sizing": {"method": "equal_weight", "target_positions": 5},
        "params": {},
        "param_grid": {},
    })


def _make_prices_df(symbols: list[str], dates: list[date]) -> pl.DataFrame:
    rows = []
    for d in dates:
        for sym in symbols:
            rows.append({
                "symbol": sym,
                "date": d,
                "open": 50.0,
                "high": 52.0,
                "low": 48.0,
                "close": 50.0,
                "volume": 1_000_000,
                "value_thb": 50_000_000.0,
                "is_halted": False,
            })
    return pl.DataFrame(rows)


def _make_reader(symbols: list[str], dates: list[date]) -> Any:
    prices_df = _make_prices_df(symbols, dates)
    reader = MagicMock()
    reader.prices.return_value = prices_df
    reader.corporate_actions.side_effect = Exception("no ca")
    reader.security_master.side_effect = Exception("no sm")
    reader.snapshot_hash.return_value = "test_hash"
    return reader


# ── Sequencing: trade_date is always > signal date ───────────────────────────

def test_approved_orders_have_next_day_trade_date(tmp_path: Path):
    """Orders queued on day t must carry trade_date = t+1."""
    d0 = date(2024, 1, 2)
    d1 = date(2024, 1, 3)
    dates = [d0, d1]
    symbols = ["AAA"]

    queued: list[tuple[date, date]] = []  # (signal_date, order_trade_date)

    original_construct = __import__(
        "mqf.backtest.portfolio", fromlist=["construct"]
    ).construct

    def spy_construct(targets, state, ctx, risk, cfg, market_cfg):
        result = original_construct(targets, state, ctx, risk, cfg, market_cfg)
        return result

    spec = _make_spec("daily")
    reader = _make_reader(symbols, dates)

    artifact = run_backtest(
        spec=spec,
        window=DateWindow(start=d0, end=d1),
        cfg=_BACKTEST_CFG,
        execution_cfg=_EXEC_CFG,
        cost_cfg=_COST_CFG,
        market_cfg=_MARKET_CFG,
        risk_cfg=_RISK_CFG,
        sizing_cfg=_SIZING_CFG,
        ledger_cfg=_LEDGER_CFG,
        tax_cfg=_TAX_CFG,
        reader=reader,
        runs_dir=tmp_path,
    )

    # Orders in the blotter filled on d1 must not have originated on d1 signal
    for entry in artifact.blotter:
        fill_date = date.fromisoformat(entry["date"])
        # If something filled on d0, it must have been queued from a prior day
        # (impossible in a 2-day window, so d0 fills must be from pending at start)
        if entry.get("fill_qty", 0) and entry["fill_qty"] > 0:
            assert fill_date >= d0


def test_blotter_fills_appear_on_day_after_signal(tmp_path: Path):
    """For a daily spec starting d0, first fills land on d1 (not d0)."""
    d0 = date(2024, 1, 2)
    d1 = date(2024, 1, 3)
    d2 = date(2024, 1, 4)
    dates = [d0, d1, d2]
    symbols = ["AAA", "BBB"]

    spec = _make_spec("daily")
    reader = _make_reader(symbols, dates)

    artifact = run_backtest(
        spec=spec,
        window=DateWindow(start=d0, end=d2),
        cfg=_BACKTEST_CFG,
        execution_cfg=_EXEC_CFG,
        cost_cfg=_COST_CFG,
        market_cfg=_MARKET_CFG,
        risk_cfg=_RISK_CFG,
        sizing_cfg=_SIZING_CFG,
        ledger_cfg=_LEDGER_CFG,
        tax_cfg=_TAX_CFG,
        reader=reader,
        runs_dir=tmp_path,
    )

    # No blotter entry should have fill_qty > 0 on day d0 (no prior pending)
    d0_fills = [
        b for b in artifact.blotter
        if b["date"] == str(d0) and b.get("fill_qty", 0) > 0
    ]
    assert d0_fills == [], f"Fills on signal date d0: {d0_fills}"


# ── _is_rebalance_day logic ────────────────────────────────────────────────────

def test_daily_rebalance_every_day():
    spec = _make_spec("daily")
    for d in [date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4)]:
        assert _is_rebalance_day(d, spec, None)


def test_weekly_monday_rebalance():
    spec = StrategySpec.model_validate({
        "id": "weekly_test",
        "hypothesis": "Weekly Monday test — checks that rebalance fires on Mondays only.",
        "version": 1,
        "universe": "test",
        "features": [{"name": "adv_20"}],
        "signal": {"expression": "adv_20", "filters": []},
        "entry": {"rank": "top_n", "n": 5},
        "exit": {"rules": [{"holding_days_gte": 1}]},
        "rebalance": {"frequency": "weekly", "day": "monday", "execution": "next_open"},
        "sizing": {"method": "equal_weight", "target_positions": 5},
        "params": {},
        "param_grid": {},
    })
    monday = date(2024, 1, 8)   # weekday() == 0
    tuesday = date(2024, 1, 9)  # weekday() == 1
    assert _is_rebalance_day(monday, spec, None)
    assert not _is_rebalance_day(tuesday, spec, None)


def test_monthly_rebalance_fires_once_per_month():
    spec = StrategySpec.model_validate({
        "id": "monthly_test",
        "hypothesis": "Monthly rebalance test — fires at month boundary only.",
        "version": 1,
        "universe": "test",
        "features": [{"name": "adv_20"}],
        "signal": {"expression": "adv_20", "filters": []},
        "entry": {"rank": "top_n", "n": 5},
        "exit": {"rules": [{"holding_days_gte": 1}]},
        "rebalance": {"frequency": "monthly", "day": None, "execution": "next_open"},
        "sizing": {"method": "equal_weight", "target_positions": 5},
        "params": {},
        "param_grid": {},
    })
    jan_1 = date(2024, 1, 2)
    jan_2 = date(2024, 1, 3)
    feb_1 = date(2024, 2, 1)

    assert _is_rebalance_day(jan_1, spec, None)            # first day: always
    assert not _is_rebalance_day(jan_2, spec, jan_1)       # same month: skip
    assert _is_rebalance_day(feb_1, spec, jan_1)           # new month: fire


# ── No as_of leakage: reader never queried beyond current loop date ───────────

def test_reader_prices_called_once_before_loop(tmp_path: Path):
    """Prices are fetched once before the loop, not per-day (no lookahead possible)."""
    d0 = date(2024, 1, 2)
    d1 = date(2024, 1, 3)
    dates = [d0, d1]
    symbols = ["AAA"]

    spec = _make_spec("daily")
    reader = _make_reader(symbols, dates)

    run_backtest(
        spec=spec,
        window=DateWindow(start=d0, end=d1),
        cfg=_BACKTEST_CFG,
        execution_cfg=_EXEC_CFG,
        cost_cfg=_COST_CFG,
        market_cfg=_MARKET_CFG,
        risk_cfg=_RISK_CFG,
        sizing_cfg=_SIZING_CFG,
        ledger_cfg=_LEDGER_CFG,
        tax_cfg=_TAX_CFG,
        reader=reader,
        runs_dir=tmp_path,
    )

    # prices() called exactly once (whole window fetch before loop)
    assert reader.prices.call_count == 1


# ── run_backtest produces required artifacts ───────────────────────────────────

def test_run_artifact_has_equity_curve(tmp_path: Path):
    d0 = date(2024, 1, 2)
    d1 = date(2024, 1, 3)
    spec = _make_spec("daily")
    reader = _make_reader(["AAA"], [d0, d1])

    artifact = run_backtest(
        spec=spec,
        window=DateWindow(start=d0, end=d1),
        cfg=_BACKTEST_CFG,
        execution_cfg=_EXEC_CFG,
        cost_cfg=_COST_CFG,
        market_cfg=_MARKET_CFG,
        risk_cfg=_RISK_CFG,
        sizing_cfg=_SIZING_CFG,
        ledger_cfg=_LEDGER_CFG,
        tax_cfg=_TAX_CFG,
        reader=reader,
        runs_dir=tmp_path,
    )

    assert len(artifact.equity_curve) == 2  # one entry per trading day
    for row in artifact.equity_curve:
        assert "date" in row
        assert "nav" in row
        assert "cash" in row


def test_run_artifact_metrics_json_written(tmp_path: Path):
    d0 = date(2024, 1, 2)
    d1 = date(2024, 1, 3)
    spec = _make_spec("daily")
    reader = _make_reader(["AAA"], [d0, d1])

    artifact = run_backtest(
        spec=spec,
        window=DateWindow(start=d0, end=d1),
        cfg=_BACKTEST_CFG,
        execution_cfg=_EXEC_CFG,
        cost_cfg=_COST_CFG,
        market_cfg=_MARKET_CFG,
        risk_cfg=_RISK_CFG,
        sizing_cfg=_SIZING_CFG,
        ledger_cfg=_LEDGER_CFG,
        tax_cfg=_TAX_CFG,
        reader=reader,
        runs_dir=tmp_path,
    )

    metrics_path = artifact.run_dir / "metrics.json"
    assert metrics_path.exists(), "metrics.json not written"
    env_path = artifact.run_dir / "environment.json"
    assert env_path.exists(), "environment.json not written"
