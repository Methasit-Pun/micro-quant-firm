"""End-to-end pipeline test: spec -> universe -> features -> orders -> risk ->
fills -> ledger -> artifact, against a real DuckDB-backed store (no mocks).

This exercises the same reader implementation (`DuckDBAsOfReader`) and the
same spec-to-signal glue (`mqf.strategy.signal.build_signal_fn`) that
production code would use — unlike the unit-level sequencing tests, which
drive `run_backtest` with a hand-built `MagicMock` reader and no real spec
compilation.

`run_backtest` has no built-in universe hook (see the "C4 integration point"
comment in engine.py); a real caller wires the universe through `signal_fn`,
which is what this test does: build the universe once, then hand only
universe members to the compiled signal function.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import polars as pl
import pytest

import mqf.features  # noqa: F401 — populates the feature registry
from mqf.backtest.engine import run_backtest
from mqf.backtest.types import DateWindow
from mqf.config.schema import (
    BacktestRunConfig,
    CostConfig,
    ExecutionConfig,
    LedgerConfig,
    MarketConfig,
    RiskConfig,
    TaxConfig,
)
from mqf.data.store.reader import DuckDBAsOfReader
from mqf.data.store.schema import create_store, get_connection
from mqf.strategy.signal import build_signal_fn
from mqf.strategy.spec import StrategySpec
from mqf.universe.builder import UniverseConfig, build_universe

_SYMBOLS = {
    # (base_close, volume) — distinct ADV so ranking/top_n is meaningful and
    # CCC's ADV is deliberately below the universe's liquidity floor.
    "AAA": (50.0, 400_000),
    "BBB": (30.0, 250_000),
    "CCC": (10.0, 5_000),
}


def _insert_security(
    conn: object, symbol: str, *, listing_date: date, knowledge_date: date
) -> None:
    conn.execute(  # type: ignore[attr-defined]
        "INSERT INTO dim_security "
        "(symbol, board, sector, listing_date, source, knowledge_date, ingested_at) "
        "VALUES (?, 'SET', 'TEST', ?, 'test', ?, ?)",
        [
            symbol,
            listing_date,
            knowledge_date,
            datetime.combine(knowledge_date, datetime.min.time()),
        ],
    )


def _insert_prices(
    conn: object, symbol: str, start: date, n_days: int, *, base_close: float, volume: int
) -> None:
    cols = (
        "symbol, trade_date, open, high, low, close, prev_close, volume, value_thb, "
        "is_halted, source, knowledge_date, ingested_at"
    )
    values = "?, ?, ?, ?, ?, ?, ?, ?, ?, false, 'test', ?, ?"
    prev_close = base_close
    d = start
    inserted = 0
    while inserted < n_days:
        if d.weekday() < 5:
            # Gentle deterministic drift so fills actually cross the spread/impact.
            close = round(base_close * (1 + 0.0008 * inserted), 4)
            conn.execute(  # type: ignore[attr-defined]
                f"INSERT INTO fact_price_eod ({cols}) VALUES ({values})",
                [
                    symbol, d, prev_close, close * 1.01, close * 0.99, close, prev_close,
                    volume, close * volume, d, datetime.combine(d, datetime.min.time()),
                ],
            )
            prev_close = close
            inserted += 1
        d += timedelta(days=1)


@pytest.fixture
def pipeline_store(tmp_path: Path) -> Path:
    db = tmp_path / "pipeline.duckdb"
    create_store(db)
    with get_connection(db, read_only=False) as conn:
        d = date(2024, 1, 1)
        end = date(2024, 4, 15)
        while d <= end:
            if d.weekday() < 5:
                conn.execute(
                    "INSERT INTO dim_trading_calendar (calendar_date, is_trading_day, session) "
                    "VALUES (?, true, 'FULL')",
                    [d],
                )
            d += timedelta(days=1)

        for symbol, (base_close, volume) in _SYMBOLS.items():
            _insert_security(
                conn, symbol, listing_date=date(2015, 1, 1), knowledge_date=date(2015, 1, 1)
            )
            _insert_prices(conn, symbol, date(2024, 1, 2), 75, base_close=base_close, volume=volume)
    return db


def _spec() -> StrategySpec:
    return StrategySpec.model_validate({
        "id": "integration_test",
        "hypothesis": "Full-pipeline plumbing check — not a real alpha signal.",
        "version": 1,
        "universe": "test_liquid",
        "features": [{"name": "adv_20"}],
        "signal": {"expression": "adv_20", "filters": []},
        "entry": {"rank": "top_n", "n": 2},
        "exit": {"rules": [{"holding_days_gte": 1}]},
        "rebalance": {"frequency": "weekly", "day": "monday", "execution": "next_open"},
        "sizing": {"method": "equal_weight", "target_positions": 2},
        "params": {},
        "param_grid": {},
    })


def _cost_cfg() -> CostConfig:
    return CostConfig.model_validate({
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


def _market_cfg() -> MarketConfig:
    return MarketConfig.model_validate({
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
        "verified_on": "2024-01-01",
    })


def _risk_cfg() -> RiskConfig:
    return RiskConfig.model_validate({
        "max_position_weight": "0.60",
        "max_positions": 5,
        "liquidity_cap_pct_adv": "0.05",
        "max_sector_weight": "1.0",
        "stop_loss_pct": "-0.50",
        "drawdown_kill_switch_pct": "-0.50",
        "max_gross_exposure": "1.0",
        "sizing": {
            "cash_buffer_pct": "0.02",
            "rebalance_tolerance": "0.20",
            "settlement_days": 2,
            "settlement_available_immediately": False,
        },
    })


def test_full_pipeline_spec_to_artifact(pipeline_store: Path, tmp_path: Path) -> None:
    reader = DuckDBAsOfReader(pipeline_store, read_only=True)
    window = DateWindow(start=date(2024, 3, 1), end=date(2024, 3, 29))

    # ── universe: real builder, real store, liquidity floor excludes CCC ──
    ucfg = UniverseConfig(
        min_adv_thb=Decimal("1000000"),
        adv_window=20,
        min_price_thb=Decimal("1"),
        min_listing_days=30,
        exclude_halted=True,
    )
    universe_result = build_universe(reader, ucfg, window.start)
    assert "AAA" in universe_result.symbols
    assert "BBB" in universe_result.symbols
    assert "CCC" not in universe_result.symbols, "CCC's ADV is below the floor and must be excluded"

    # ── spec -> features -> signal: the real D4 compiler, not a test stand-in ──
    compiled_signal_fn = build_signal_fn(_spec())

    def signal_fn(
        symbols: list[str], as_of: date, prices_df: pl.DataFrame, params: dict
    ) -> pl.DataFrame:
        # ── universe: restrict candidates before scoring ──
        candidates = [s for s in symbols if s in universe_result.symbols]
        return compiled_signal_fn(candidates, as_of, prices_df, params)

    artifact = run_backtest(
        spec=_spec(),
        window=window,
        cfg=BacktestRunConfig.model_validate({
            "initial_capital": "100000",
            "execution_timing": "next_open",
            "delisting_haircut_pct": "0.00",
            "seed": 7,
            "signal_lag_days": 1,
        }),
        execution_cfg=ExecutionConfig.model_validate({
            "slippage_model": "spread_plus_impact",
            "impact_k": "0.1",
            "max_participation_pct": "0.10",
            "unfilled_policy": "carry",
            "carry_days": 2,
        }),
        cost_cfg=_cost_cfg(),
        market_cfg=_market_cfg(),
        risk_cfg=_risk_cfg(),
        sizing_cfg=_risk_cfg().sizing,
        ledger_cfg=LedgerConfig.model_validate({
            "cost_basis_method": "average_cost", "settlement_days": 2,
        }),
        tax_cfg=TaxConfig.model_validate({"dividend_withholding_rate": "0.10"}),
        reader=reader,
        runs_dir=tmp_path / "runs",
        signal_fn=signal_fn,
    )

    # ── orders -> risk -> fills: the engine actually traded through the real path ──
    filled = [b for b in artifact.blotter if b.get("fill_qty", 0) and b["fill_qty"] > 0]
    assert filled, (
        "expected at least one real fill through universe -> features -> orders -> risk"
        " -> execution"
    )
    for b in filled:
        assert b["symbol"] in ("AAA", "BBB"), (
            "CCC was excluded from the universe and must never trade"
        )
        assert Decimal(b["total_cost"]) > 0, "E1 cost model must have priced every real fill"

    # ── ledger -> artifact: NAV identity holds and artifacts are on disk ──
    assert len(artifact.equity_curve) > 0
    final_nav = Decimal(artifact.metrics["final_nav"])
    initial = Decimal(artifact.metrics["initial_capital"])
    expected_return = ((final_nav - initial) / initial).quantize(Decimal("0.0001"))
    assert Decimal(artifact.metrics["total_return"]) == expected_return

    assert (artifact.run_dir / "metrics.json").exists()
    assert (artifact.run_dir / "environment.json").exists()
    assert (artifact.run_dir / "equity_curve.parquet").exists()
    assert (artifact.run_dir / "blotter.parquet").exists()


def test_per_day_commission_basis_rejected_before_any_work(
    pipeline_store: Path, tmp_path: Path
) -> None:
    """CostConfig.min_commission_basis='per_day' must fail fast, not silently undercharge."""
    from mqf.backtest.engine import UnsupportedCostConfigError

    reader = DuckDBAsOfReader(pipeline_store, read_only=True)
    bad_cost_cfg = _cost_cfg().model_copy(update={"min_commission_basis": "per_day"})

    with pytest.raises(UnsupportedCostConfigError):
        run_backtest(
            spec=_spec(),
            window=DateWindow(start=date(2024, 3, 1), end=date(2024, 3, 4)),
            cfg=BacktestRunConfig.model_validate({
                "initial_capital": "100000",
                "execution_timing": "next_open",
                "delisting_haircut_pct": "0.00",
                "seed": 7,
                "signal_lag_days": 1,
            }),
            execution_cfg=ExecutionConfig.model_validate({
                "slippage_model": "spread_plus_impact",
                "impact_k": "0.1",
                "max_participation_pct": "0.10",
                "unfilled_policy": "carry",
                "carry_days": 2,
            }),
            cost_cfg=bad_cost_cfg,
            market_cfg=_market_cfg(),
            risk_cfg=_risk_cfg(),
            sizing_cfg=_risk_cfg().sizing,
            ledger_cfg=LedgerConfig.model_validate({
                "cost_basis_method": "average_cost", "settlement_days": 2,
            }),
            tax_cfg=TaxConfig.model_validate({"dividend_withholding_rate": "0.10"}),
            reader=reader,
            runs_dir=tmp_path / "runs",
        )
