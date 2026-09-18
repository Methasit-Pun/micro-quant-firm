"""E3 edge-case coverage: helper functions and engine branches not reached by
the sequencing-discipline tests in test_loop_sequencing.py — stop-loss queuing,
kill-switch flattening, cost-config guard, data-warning paths, corporate
actions, NO_BAR handling, non-rebalance days, custom signal_fn, and the
score_weight/inverse_vol sizing methods.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import polars as pl
import pytest

from mqf.backtest.engine import (
    UnsupportedCostConfigError,
    UnsupportedSizingError,
    _apply_stop_losses,
    _flatten_on_kill_switch,
    run_backtest,
)
from mqf.backtest.ledger import Ledger
from mqf.backtest.types import DateWindow, Fill
from mqf.config.schema import (
    BacktestRunConfig,
    CostConfig,
    ExecutionConfig,
    LedgerConfig,
    MarketConfig,
    RiskConfig,
    TaxConfig,
)
from mqf.market.costs import cost_of_side
from mqf.market.types import MarketContext, PriceBar, Side
from mqf.risk.engine import DrawdownKillSwitch
from mqf.risk.types import ApprovedOrder, PortfolioState, Position
from mqf.strategy.spec import StrategySpec

_D = date(2024, 1, 2)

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


def _make_spec(freq: str = "daily", day: str | None = None, method: str = "equal_weight",
               n: int = 5) -> StrategySpec:
    return StrategySpec.model_validate({
        "id": "test_cov",
        "hypothesis": "Coverage test spec exercising engine branches, not a real trading idea.",
        "version": 1,
        "universe": "test",
        "features": [{"name": "adv_20"}],
        "signal": {"expression": "adv_20", "filters": []},
        "entry": {"rank": "top_n", "n": n},
        "exit": {"rules": [{"holding_days_gte": 1}]},
        "rebalance": {"frequency": freq, "day": day, "execution": "next_open"},
        "sizing": {"method": method, "target_positions": n},
        "params": {},
        "param_grid": {},
    })


def _bar(symbol: str, d: date, o: str, h: str, low: str, c: str, vol: int = 1_000_000) -> PriceBar:
    return PriceBar(
        symbol=symbol, date=d,
        open=Decimal(o), high=Decimal(h), low=Decimal(low), close=Decimal(c),
        volume=vol, value_thb=Decimal(c) * vol, is_halted=False,
    )


def _ctx(d: date, symbols: list[str]) -> MarketContext:
    return MarketContext(
        trade_date=d,
        prev_close={s: Decimal("50.00") for s in symbols},
        bars={},
        halted=frozenset(),
        adv_20={s: Decimal("100000000") for s in symbols},
        sector={},
        listed=frozenset(symbols),
    )


def _reader(rows: list[dict]) -> Any:
    reader = MagicMock()
    reader.prices.return_value = pl.DataFrame(rows)
    reader.corporate_actions.side_effect = Exception("no ca")
    reader.security_master.side_effect = Exception("no sm")
    reader.snapshot_hash.return_value = "test_hash"
    return reader


def _price_rows(symbols: list[str], dates: list[date], **overrides: dict) -> list[dict]:
    rows = []
    for d in dates:
        for sym in symbols:
            row = {
                "symbol": sym, "date": d,
                "open": 50.0, "high": 52.0, "low": 48.0, "close": 50.0,
                "volume": 1_000_000, "value_thb": 50_000_000.0, "is_halted": False,
            }
            if sym in overrides and d in overrides[sym]:
                row.update(overrides[sym][d])
            rows.append(row)
    return rows


# ── _apply_stop_losses: direct unit tests ─────────────────────────────────────

def test_apply_stop_losses_noop_when_disabled():
    risk_cfg = _RISK_CFG.model_copy(update={"stop_loss_pct": None})
    state = PortfolioState(
        cash=Decimal("0"), settled_cash=Decimal("0"),
        positions={"AAA": Position("AAA", 100, Decimal("50"), _D)},
        nav=Decimal("5000"), peak_nav=Decimal("5000"), realised_pnl=Decimal("0"),
    )
    ctx = _ctx(_D, ["AAA"])
    pending: list[ApprovedOrder] = []
    _apply_stop_losses(state, ctx, risk_cfg, None, pending, _D)
    assert pending == []


def test_apply_stop_losses_skips_zero_avg_cost():
    state = PortfolioState(
        cash=Decimal("0"), settled_cash=Decimal("0"),
        positions={"AAA": Position("AAA", 100, Decimal("0"), _D)},
        nav=Decimal("5000"), peak_nav=Decimal("5000"), realised_pnl=Decimal("0"),
    )
    ctx = _ctx(_D, ["AAA"])
    pending: list[ApprovedOrder] = []
    _apply_stop_losses(state, ctx, _RISK_CFG, None, pending, _D)
    assert pending == []


def test_apply_stop_losses_queues_exit_when_triggered():
    # avg_cost=50, prev_close=50 in ctx default but override via a fresh ctx
    # where price is down 30% from avg_cost -> below -20% stop.
    state = PortfolioState(
        cash=Decimal("0"), settled_cash=Decimal("0"),
        positions={"AAA": Position("AAA", 100, Decimal("50"), _D)},
        nav=Decimal("3500"), peak_nav=Decimal("5000"), realised_pnl=Decimal("0"),
    )
    ctx = MarketContext(
        trade_date=_D, prev_close={"AAA": Decimal("35.00")}, bars={},
        halted=frozenset(), adv_20={"AAA": Decimal("1000000")}, sector={},
        listed=frozenset(["AAA"]),
    )
    pending: list[ApprovedOrder] = []
    _apply_stop_losses(state, ctx, _RISK_CFG, None, pending, _D)
    assert len(pending) == 1
    assert pending[0].side == Side.SELL
    assert pending[0].approved_qty == 100
    assert "RSK_STOP_LOSS" in pending[0].binding_rules


# ── _flatten_on_kill_switch: direct unit test ─────────────────────────────────

def test_flatten_on_kill_switch_liquidates_position():
    ledger = Ledger(Decimal("50000"), _LEDGER_CFG, _TAX_CFG)
    buy_fill = Fill(
        symbol="AAA", side=Side.BUY, qty=100, price=Decimal("50.00"),
        costs=cost_of_side(100, Decimal("50.00"), Side.BUY, _COST_CFG),
        unfilled_qty=0, reason=None,
    )
    ledger.apply_fill(buy_fill, _D)
    assert "AAA" in ledger.state.positions

    ksc = DrawdownKillSwitch(drawdown=Decimal("0.30"), flatten_symbols=["AAA"])
    bars_today = {"AAA": _bar("AAA", _D, "50", "52", "48", "50")}
    ctx = _ctx(_D, ["AAA"])
    _flatten_on_kill_switch(
        ksc, ledger.state, bars_today, ctx, _EXEC_CFG, _COST_CFG, _MARKET_CFG, ledger, _D,
    )
    assert "AAA" not in ledger.state.positions


# ── UnsupportedCostConfigError guard ──────────────────────────────────────────

def test_run_backtest_rejects_per_day_cost_basis(tmp_path: Path):
    per_day_cfg = _COST_CFG.model_copy(update={"min_commission_basis": "per_day"})
    reader = _reader(_price_rows(["AAA"], [date(2024, 1, 2), date(2024, 1, 3)]))
    with pytest.raises(UnsupportedCostConfigError):
        run_backtest(
            spec=_make_spec("daily"),
            window=DateWindow(start=date(2024, 1, 2), end=date(2024, 1, 3)),
            cfg=_BACKTEST_CFG, execution_cfg=_EXEC_CFG, cost_cfg=per_day_cfg,
            market_cfg=_MARKET_CFG, risk_cfg=_RISK_CFG, sizing_cfg=_SIZING_CFG,
            ledger_cfg=_LEDGER_CFG, tax_cfg=_TAX_CFG, reader=reader, runs_dir=tmp_path,
        )


# ── trade_date -> date column rename ──────────────────────────────────────────

def test_run_backtest_normalizes_trade_date_column(tmp_path: Path):
    d0, d1 = date(2024, 1, 2), date(2024, 1, 3)
    rows = _price_rows(["AAA"], [d0, d1])
    for row in rows:
        row["trade_date"] = row.pop("date")
    reader = _reader(rows)
    artifact = run_backtest(
        spec=_make_spec("daily"),
        window=DateWindow(start=d0, end=d1),
        cfg=_BACKTEST_CFG, execution_cfg=_EXEC_CFG, cost_cfg=_COST_CFG,
        market_cfg=_MARKET_CFG, risk_cfg=_RISK_CFG, sizing_cfg=_SIZING_CFG,
        ledger_cfg=_LEDGER_CFG, tax_cfg=_TAX_CFG, reader=reader, runs_dir=tmp_path,
    )
    assert len(artifact.equity_curve) == 2


# ── security_master present but missing 'sector' column ──────────────────────

def test_run_backtest_warns_when_security_master_missing_sector(tmp_path: Path):
    d0, d1 = date(2024, 1, 2), date(2024, 1, 3)
    reader = _reader(_price_rows(["AAA"], [d0, d1]))
    reader.security_master.side_effect = None
    reader.security_master.return_value = pl.DataFrame({"symbol": ["AAA"]})
    artifact = run_backtest(
        spec=_make_spec("daily"),
        window=DateWindow(start=d0, end=d1),
        cfg=_BACKTEST_CFG, execution_cfg=_EXEC_CFG, cost_cfg=_COST_CFG,
        market_cfg=_MARKET_CFG, risk_cfg=_RISK_CFG, sizing_cfg=_SIZING_CFG,
        ledger_cfg=_LEDGER_CFG, tax_cfg=_TAX_CFG, reader=reader, runs_dir=tmp_path,
    )
    assert any("sector" in w for w in artifact.assumptions["data_warnings"])


# ── Corporate actions applied on ex_date and pay_date ─────────────────────────

def test_run_backtest_applies_corporate_actions(tmp_path: Path):
    d0, d1 = date(2024, 1, 2), date(2024, 1, 3)
    reader = _reader(_price_rows(["AAA"], [d0, d1]))
    reader.corporate_actions.side_effect = None
    reader.corporate_actions.return_value = pl.DataFrame({
        "symbol": ["AAA"],
        "ex_date": [d0],
        "pay_date": [d0],
        "action_type": ["cash_dividend"],
        "amount": [1.0],
    })
    artifact = run_backtest(
        spec=_make_spec("daily"),
        window=DateWindow(start=d0, end=d1),
        cfg=_BACKTEST_CFG, execution_cfg=_EXEC_CFG, cost_cfg=_COST_CFG,
        market_cfg=_MARKET_CFG, risk_cfg=_RISK_CFG, sizing_cfg=_SIZING_CFG,
        ledger_cfg=_LEDGER_CFG, tax_cfg=_TAX_CFG, reader=reader, runs_dir=tmp_path,
    )
    assert len(artifact.equity_curve) == 2


# ── NO_BAR blotter entry when a pending order's symbol has no bar today ──────

def test_run_backtest_records_no_bar_when_symbol_missing_on_execution_day(tmp_path: Path):
    d0, d1, d2 = date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4)
    # AAA only trades on d0 and d1 (so a d1-signalled order for AAA has
    # nothing to execute against on d2); BBB trades every day so the window
    # (and AAA's own d0/d1 presence) stays intact.
    rows = _price_rows(["BBB"], [d0, d1, d2]) + _price_rows(["AAA"], [d0, d1])
    reader = _reader(rows)
    artifact = run_backtest(
        spec=_make_spec("daily", n=2),
        window=DateWindow(start=d0, end=d2),
        cfg=_BACKTEST_CFG, execution_cfg=_EXEC_CFG, cost_cfg=_COST_CFG,
        market_cfg=_MARKET_CFG, risk_cfg=_RISK_CFG, sizing_cfg=_SIZING_CFG,
        ledger_cfg=_LEDGER_CFG, tax_cfg=_TAX_CFG, reader=reader, runs_dir=tmp_path,
    )
    no_bar_entries = [b for b in artifact.blotter if b.get("reason") == "NO_BAR"]
    assert len(no_bar_entries) >= 1


# ── Non-rebalance day is skipped (weekly, non-Monday) ─────────────────────────

def test_run_backtest_skips_non_rebalance_day(tmp_path: Path):
    monday = date(2024, 1, 8)
    tuesday = date(2024, 1, 9)
    reader = _reader(_price_rows(["AAA"], [monday, tuesday]))
    artifact = run_backtest(
        spec=_make_spec("weekly", day="monday"),
        window=DateWindow(start=monday, end=tuesday),
        cfg=_BACKTEST_CFG, execution_cfg=_EXEC_CFG, cost_cfg=_COST_CFG,
        market_cfg=_MARKET_CFG, risk_cfg=_RISK_CFG, sizing_cfg=_SIZING_CFG,
        ledger_cfg=_LEDGER_CFG, tax_cfg=_TAX_CFG, reader=reader, runs_dir=tmp_path,
    )
    assert len(artifact.equity_curve) == 2


# ── Custom signal_fn, including one returning an empty frame ─────────────────

def test_run_backtest_uses_custom_signal_fn(tmp_path: Path):
    d0, d1 = date(2024, 1, 2), date(2024, 1, 3)
    reader = _reader(_price_rows(["AAA", "BBB"], [d0, d1]))

    def signal_fn(symbols, as_of, prices_df, params):
        return pl.DataFrame({"symbol": symbols, "score": [2.0] * len(symbols)})

    artifact = run_backtest(
        spec=_make_spec("daily"),
        window=DateWindow(start=d0, end=d1),
        cfg=_BACKTEST_CFG, execution_cfg=_EXEC_CFG, cost_cfg=_COST_CFG,
        market_cfg=_MARKET_CFG, risk_cfg=_RISK_CFG, sizing_cfg=_SIZING_CFG,
        ledger_cfg=_LEDGER_CFG, tax_cfg=_TAX_CFG, reader=reader, runs_dir=tmp_path,
        signal_fn=signal_fn,
    )
    assert len(artifact.equity_curve) == 2


def test_run_backtest_handles_empty_signal_frame(tmp_path: Path):
    d0, d1 = date(2024, 1, 2), date(2024, 1, 3)
    reader = _reader(_price_rows(["AAA"], [d0, d1]))

    def empty_signal_fn(symbols, as_of, prices_df, params):
        return pl.DataFrame({"symbol": [], "score": []})

    artifact = run_backtest(
        spec=_make_spec("daily"),
        window=DateWindow(start=d0, end=d1),
        cfg=_BACKTEST_CFG, execution_cfg=_EXEC_CFG, cost_cfg=_COST_CFG,
        market_cfg=_MARKET_CFG, risk_cfg=_RISK_CFG, sizing_cfg=_SIZING_CFG,
        ledger_cfg=_LEDGER_CFG, tax_cfg=_TAX_CFG, reader=reader, runs_dir=tmp_path,
        signal_fn=empty_signal_fn,
    )
    assert len(artifact.equity_curve) == 2


# ── score_weight and inverse_vol sizing methods ───────────────────────────────

def test_run_backtest_score_weight_sizing(tmp_path: Path):
    d0, d1 = date(2024, 1, 2), date(2024, 1, 3)
    reader = _reader(_price_rows(["AAA", "BBB"], [d0, d1]))
    artifact = run_backtest(
        spec=_make_spec("daily", method="score_weight"),
        window=DateWindow(start=d0, end=d1),
        cfg=_BACKTEST_CFG, execution_cfg=_EXEC_CFG, cost_cfg=_COST_CFG,
        market_cfg=_MARKET_CFG, risk_cfg=_RISK_CFG, sizing_cfg=_SIZING_CFG,
        ledger_cfg=_LEDGER_CFG, tax_cfg=_TAX_CFG, reader=reader, runs_dir=tmp_path,
    )
    assert len(artifact.equity_curve) == 2


def test_run_backtest_refuses_unimplemented_sizing_method(tmp_path: Path):
    """`inverse_vol` validates as a spec but the engine cannot apply it.

    It must refuse rather than quietly equal-weight, or the run artifact would
    claim a sizing method that was never used.
    """
    d0, d1 = date(2024, 1, 2), date(2024, 1, 3)
    reader = _reader(_price_rows(["AAA", "BBB"], [d0, d1]))
    with pytest.raises(UnsupportedSizingError, match="inverse_vol"):
        run_backtest(
            spec=_make_spec("daily", method="inverse_vol"),
            window=DateWindow(start=d0, end=d1),
            cfg=_BACKTEST_CFG, execution_cfg=_EXEC_CFG, cost_cfg=_COST_CFG,
            market_cfg=_MARKET_CFG, risk_cfg=_RISK_CFG, sizing_cfg=_SIZING_CFG,
            ledger_cfg=_LEDGER_CFG, tax_cfg=_TAX_CFG, reader=reader, runs_dir=tmp_path,
        )


# ── Drawdown kill-switch reached through construct()/apply() mid-rebalance ──

def test_run_backtest_survives_kill_switch_during_rebalance(tmp_path: Path):
    # A single-name, heavily-weighted book that craters overnight: by the
    # third day the position's stale-priced weight vastly overshoots target
    # (nav has already cratered via mark-to-market while the weight calc
    # still references the prior day's close), forcing a resize/exit through
    # RiskEngine.apply() at a point where the drawdown is already breached.
    d0, d1, d2 = date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4)
    rows = [
        {"symbol": "AAA", "date": d0, "open": 100.0, "high": 100.0, "low": 100.0,
         "close": 100.0, "volume": 1_000_000, "value_thb": 100_000_000.0, "is_halted": False},
        {"symbol": "AAA", "date": d1, "open": 100.0, "high": 100.0, "low": 100.0,
         "close": 100.0, "volume": 1_000_000, "value_thb": 100_000_000.0, "is_halted": False},
        {"symbol": "AAA", "date": d2, "open": 10.0, "high": 10.0, "low": 10.0,
         "close": 10.0, "volume": 1_000_000, "value_thb": 10_000_000.0, "is_halted": False},
    ]
    reader = _reader(rows)
    lenient_risk_cfg = _RISK_CFG.model_copy(update={"max_position_weight": Decimal("0.9")})
    artifact = run_backtest(
        spec=_make_spec("daily", n=1),
        window=DateWindow(start=d0, end=d2),
        cfg=_BACKTEST_CFG, execution_cfg=_EXEC_CFG, cost_cfg=_COST_CFG,
        market_cfg=_MARKET_CFG, risk_cfg=lenient_risk_cfg, sizing_cfg=lenient_risk_cfg.sizing,
        ledger_cfg=_LEDGER_CFG, tax_cfg=_TAX_CFG, reader=reader, runs_dir=tmp_path,
    )
    # The assertion that matters is that this completes at all: a real
    # drawdown breach reached through construct()'s risk.apply() call used to
    # crash the backtest with an uncaught DrawdownKillSwitch.
    assert len(artifact.equity_curve) == 3
