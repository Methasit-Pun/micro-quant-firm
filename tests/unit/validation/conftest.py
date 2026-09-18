"""Shared fixtures for the Epic G (validation) test suite.

The synthetic panel is a zero-drift random walk: daily returns are i.i.d.
noise, uncorrelated with each symbol's (also random but fixed) liquidity
level. Any strategy whose signal is liquidity-based (like
`specs/reference/overfit_trap.yaml`, which ranks on `adv_20`) therefore has
zero true expected edge on this fixture by construction -- which is exactly
what should make the gate reject it, without needing to hand-craft a
spurious in-sample-only pattern.
"""

from __future__ import annotations

import random
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from mqf.config.schema import (
    BacktestRunConfig,
    CostConfig,
    ExecutionConfig,
    LedgerConfig,
    MarketConfig,
    RiskConfig,
    TaxConfig,
)
from mqf.validation.runner import EngineConfigBundle

N_SYMBOLS = 12
N_YEARS = 4

COST_CFG = CostConfig.model_validate({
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

MARKET_CFG = MarketConfig.model_validate({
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

RISK_CFG = RiskConfig.model_validate({
    "max_position_weight": "0.30",
    "max_positions": 5,
    "liquidity_cap_pct_adv": "0.05",
    "max_sector_weight": "1.0",
    "stop_loss_pct": None,
    "drawdown_kill_switch_pct": "-0.90",
    "max_gross_exposure": "1.0",
    "max_acceptable_dd": "-0.60",
    "sizing": {
        "cash_buffer_pct": "0.02",
        "rebalance_tolerance": "0.20",
        "settlement_days": 2,
        "settlement_available_immediately": False,
    },
})

EXEC_CFG = ExecutionConfig.model_validate({
    "slippage_model": "zero",
    "impact_k": "0.0",
    "max_participation_pct": "0.50",
    "unfilled_policy": "carry",
    "carry_days": 2,
})

BACKTEST_CFG = BacktestRunConfig.model_validate({
    "initial_capital": "50000",
    "execution_timing": "next_open",
    "delisting_haircut_pct": "0.00",
    "seed": 42,
    "signal_lag_days": 1,
})

LEDGER_CFG = LedgerConfig.model_validate({
    "cost_basis_method": "average_cost", "settlement_days": 2
})
TAX_CFG = TaxConfig.model_validate({"dividend_withholding_rate": "0.10"})


def _trading_dates(start: date, years: int) -> list[date]:
    end = date(start.year + years, start.month, start.day)
    dates = []
    d = start
    while d < end:
        if d.weekday() < 5:  # Mon-Fri
            dates.append(d)
        d += timedelta(days=1)
    return dates


def make_synthetic_panel(
    *,
    n_symbols: int = N_SYMBOLS,
    n_years: int = N_YEARS,
    seed: int = 7,
    start: date = date(2018, 1, 2),
) -> pl.DataFrame:
    """Zero-drift random-walk OHLCV panel: `n_symbols` names over `n_years` years."""
    rng = random.Random(seed)
    dates = _trading_dates(start, n_years)
    symbols = [f"SYM{i:02d}" for i in range(n_symbols)]
    # Fixed per-symbol liquidity level, independent of the return process.
    liquidity_level = {sym: rng.uniform(1e6, 5e7) for sym in symbols}

    rows: list[dict[str, Any]] = []
    price = {sym: rng.uniform(20.0, 60.0) for sym in symbols}
    for d in dates:
        for sym in symbols:
            ret = rng.gauss(0.0, 0.015)
            price[sym] = max(1.0, price[sym] * (1.0 + ret))
            close = round(price[sym], 2)
            open_ = round(close * (1 + rng.gauss(0, 0.003)), 2)
            high = round(max(open_, close) * (1 + abs(rng.gauss(0, 0.004))), 2)
            low = round(min(open_, close) * (1 - abs(rng.gauss(0, 0.004))), 2)
            adv = liquidity_level[sym] / close
            volume = int(max(1000, rng.gauss(adv, adv * 0.1)))
            rows.append({
                "symbol": sym, "date": d, "open": open_, "high": high, "low": low, "close": close,
                "volume": volume, "value_thb": round(volume * close, 2), "is_halted": False,
            })
    return pl.DataFrame(rows)


class SyntheticReader:
    """Minimal AsOfReader-shaped fixture reader over an in-memory panel, for tests only."""

    def __init__(self, panel: pl.DataFrame) -> None:
        self._panel = panel

    def prices(
        self, symbols: Any, start: date, end: date, as_of: date, adjusted: bool = True
    ) -> pl.DataFrame:
        df = self._panel
        if symbols is not None:
            df = df.filter(pl.col("symbol").is_in(list(symbols)))
        return df.filter((pl.col("date") >= start) & (pl.col("date") <= end))

    def corporate_actions(self, *args: Any, **kwargs: Any) -> pl.DataFrame:
        raise RuntimeError("no corporate actions in the synthetic fixture")

    def security_master(self, as_of: date) -> pl.DataFrame:
        raise RuntimeError("no security master in the synthetic fixture")

    def trading_days(self, start: date, end: date) -> list[date]:
        dates = self._panel.filter((pl.col("date") >= start) & (pl.col("date") <= end))["date"]
        return sorted(dates.unique().to_list())

    def snapshot_hash(self) -> str:
        return "synthetic_fixture_v1"


@pytest.fixture(scope="session")
def synthetic_panel() -> pl.DataFrame:
    return make_synthetic_panel()


@pytest.fixture
def synthetic_reader(synthetic_panel: pl.DataFrame) -> SyntheticReader:
    return SyntheticReader(synthetic_panel)


@pytest.fixture
def engine_cfg(tmp_path: Path) -> EngineConfigBundle:
    return EngineConfigBundle(
        backtest=BACKTEST_CFG, execution=EXEC_CFG, cost=COST_CFG, market=MARKET_CFG,
        risk=RISK_CFG, sizing=RISK_CFG.sizing, ledger=LEDGER_CFG, tax=TAX_CFG,
        config_hash="test_config_hash",
    )


@pytest.fixture
def runs_dir(tmp_path: Path) -> Path:
    d = tmp_path / "runs"
    d.mkdir(parents=True, exist_ok=True)
    return d
