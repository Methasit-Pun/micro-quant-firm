"""E3 — Backtest event loop and run artifacts.

Sequencing discipline (one day t):
  1. Mark to market (E5)
  2. Apply corporate actions for ex_date == t (E5)
  3. Execute pending orders from t-1 (E4)   ← BEFORE signal
  4. Check stops and drawdown kill-switch (F1)
  5. Build universe as_of t
  6. Compute features as_of t
  7. Generate signal and target weights
  8. Construct orders (F2) → risk engine (F1)
  9. Queue orders for execution at t+1
 10. Snapshot portfolio state

Step 3 before step 6 is the essential discipline: no same-day signal fill.
"""

from __future__ import annotations

import hashlib
import json
import platform
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, cast

import polars as pl

from mqf.backtest.execution import simulate_fill
from mqf.backtest.ledger import Ledger
from mqf.backtest.portfolio import construct
from mqf.backtest.types import CorporateAction, DateWindow, TargetWeight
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
from mqf.logging import get_logger
from mqf.market.types import MarketContext, PriceBar, Side
from mqf.risk.engine import DrawdownKillSwitch, RiskEngine
from mqf.risk.types import ApprovedOrder, PortfolioState
from mqf.strategy.spec import StrategySpec

logger = get_logger(__name__)

_CENT = Decimal("0.01")
_ZERO = Decimal("0")


class UnsupportedCostConfigError(ValueError):
    """Raised when CostConfig asks for behaviour the engine cannot deliver."""


class UnsupportedSizingError(ValueError):
    """Raised when a StrategySpec asks for a sizing method the engine cannot deliver."""


@dataclass(frozen=True)
class RunArtifact:
    run_id: str
    spec_hash: str
    config_hash: str
    data_snapshot_hash: str
    equity_curve: list[dict[str, Any]]
    blotter: list[dict[str, Any]]
    positions_history: list[dict[str, Any]]
    metrics: dict[str, Any]
    environment: dict[str, str]
    assumptions: dict[str, Any]
    run_dir: Path


def _make_run_id(spec_hash: str, config_hash: str, data_hash: str, window: DateWindow) -> str:
    blob = f"{spec_hash}|{config_hash}|{data_hash}|{window.start}|{window.end}"
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def _environment_info() -> dict[str, str]:
    return {
        "python": sys.version,
        "platform": platform.platform(),
        "polars": pl.__version__,
    }


def _is_rebalance_day(d: date, spec: StrategySpec, prev_rebalance: date | None) -> bool:
    freq = spec.rebalance.frequency
    if freq == "daily":
        return True
    if freq == "weekly":
        day_name = (spec.rebalance.day or "monday").lower()
        day_map = {
            "monday": 0, "tuesday": 1, "wednesday": 2,
            "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6,
        }
        return d.weekday() == day_map.get(day_name, 0)
    if freq == "monthly":
        if prev_rebalance is None:
            return True
        return d.month != prev_rebalance.month or d.year != prev_rebalance.year
    return False  # on_signal — caller handles


def _build_market_context(
    d: date,
    all_bars: dict[str, PriceBar],
    prev_closes: dict[str, Decimal],
    adv_20: dict[str, Decimal],
    sectors: dict[str, str],
    listed: frozenset[str],
    halted: frozenset[str],
    trading_days: frozenset[date],
) -> MarketContext:
    return MarketContext(
        trade_date=d,
        prev_close=prev_closes,
        bars=all_bars,
        halted=halted,
        adv_20=adv_20,
        sector=sectors,
        listed=listed,
        trading_days=trading_days,
    )


def _prices_df_to_bars(df: pl.DataFrame, d: date) -> dict[str, PriceBar]:
    day_df = df.filter(pl.col("date") == d)
    bars: dict[str, PriceBar] = {}
    for row in day_df.iter_rows(named=True):
        sym = row["symbol"]
        bars[sym] = PriceBar(
            symbol=sym,
            date=d,
            open=Decimal(str(row.get("open", row.get("close", 0)))),
            high=Decimal(str(row.get("high", row.get("close", 0)))),
            low=Decimal(str(row.get("low", row.get("close", 0)))),
            close=Decimal(str(row["close"])),
            volume=int(row.get("volume", 0)),
            value_thb=Decimal(str(row.get("value_thb", row.get("volume", 0)))),
            is_halted=bool(row.get("is_halted", False)),
        )
    return bars


def _compute_adv_20(
    prices_df: pl.DataFrame, d: date, window: int = 20
) -> dict[str, Decimal]:
    cutoff = d - timedelta(days=window * 2)  # rough calendar approximation
    recent = prices_df.filter(
        (pl.col("date") < d) & (pl.col("date") >= cutoff)
    )
    adv: dict[str, Decimal] = {}
    col = "value_thb" if "value_thb" in recent.columns else "volume"
    for sym, grp in recent.group_by("symbol"):
        vals = grp.sort("date")[col].tail(window)
        if len(vals) > 0:
            adv[sym[0]] = Decimal(str(round(cast(float, vals.mean()), 2)))
    return adv


def _apply_stop_losses(
    state: PortfolioState,
    ctx: MarketContext,
    risk_cfg: RiskConfig,
    ledger: Ledger,
    pending_orders: list[ApprovedOrder],
    d: date,
) -> None:
    if risk_cfg.stop_loss_pct is None:
        return
    for symbol, pos in list(state.positions.items()):
        price = ctx.prev_close.get(symbol, pos.avg_cost)
        if pos.avg_cost <= 0:
            continue
        pnl_pct = (price - pos.avg_cost) / pos.avg_cost
        if pnl_pct <= risk_cfg.stop_loss_pct:
            # Force exit — queue a sell order for immediate execution
            exit_order = ApprovedOrder(
                symbol=symbol,
                side=Side.SELL,
                approved_qty=pos.qty,
                ref_price=price,
                trade_date=d,
                binding_rules=("RSK_STOP_LOSS",),
                notes=(f"stop triggered: pnl={float(pnl_pct):.1%}",),
            )
            pending_orders.append(exit_order)


def _flatten_on_kill_switch(
    ksc: DrawdownKillSwitch,
    state: PortfolioState,
    bars_today: dict[str, PriceBar],
    ctx: MarketContext,
    execution_cfg: ExecutionConfig,
    cost_cfg: CostConfig,
    market_cfg: MarketConfig,
    ledger: Ledger,
    d: date,
) -> None:
    for symbol in ksc.flatten_symbols:
        pos = state.positions.get(symbol)
        if pos and pos.qty > 0:
            bar = bars_today.get(symbol)
            if bar:
                exit_order = ApprovedOrder(
                    symbol=symbol, side=Side.SELL, approved_qty=pos.qty,
                    ref_price=bar.close, trade_date=d,
                    binding_rules=("RSK_DRAWDOWN",), notes=("kill-switch flatten",),
                )
                fill = simulate_fill(exit_order, bar, ctx, execution_cfg, cost_cfg, market_cfg)
                if fill.qty > 0:
                    ledger.apply_fill(fill, d)


def _load_backtest_data(
    reader: Any, window: DateWindow
) -> tuple[pl.DataFrame, list[date], frozenset[date], pl.DataFrame, dict[str, str], list[str]]:
    """Load prices, corporate actions, and security master for the window.

    Returns (prices_df, all_dates_in_window, trading_days, ca_df, sectors, data_warnings).
    """
    # Warm-up: start fetching data before the window to build features
    lookback_buffer = 90  # days; enough for 63-day features
    fetch_start = window.start - timedelta(days=lookback_buffer)

    # Load all price data for the window
    prices_df = reader.prices(None, fetch_start, window.end, window.end)
    # AsOfReader.prices() returns `trade_date` (see AsOfReader protocol); the
    # rest of this module filters on `date` throughout. Normalize once here so
    # a real reader and a test double that already uses `date` both work.
    if "trade_date" in prices_df.columns and "date" not in prices_df.columns:
        prices_df = prices_df.rename({"trade_date": "date"})

    # Load all trading dates
    all_dates_in_window = sorted(
        prices_df.filter(
            (pl.col("date") >= window.start) & (pl.col("date") <= window.end)
        )["date"].unique().to_list()
    )
    trading_days: frozenset[date] = frozenset(all_dates_in_window)

    # Load corporate actions
    all_symbols = prices_df["symbol"].unique().to_list()
    try:
        ca_df = reader.corporate_actions(all_symbols, fetch_start, window.end, window.end)
    except (AttributeError, Exception):
        ca_df = pl.DataFrame()

    # Load security master for sectors
    data_warnings: list[str] = []
    try:
        sm = reader.security_master(window.end)
        sectors: dict[str, str] = {}
        if "symbol" in sm.columns and "sector" in sm.columns:
            for row in sm.iter_rows(named=True):
                sectors[row["symbol"]] = row.get("sector", "UNKNOWN")
        else:
            data_warnings.append(
                "security_master() returned no 'sector' column; RSK_SECTOR is inactive "
                "for this run"
            )
    except Exception as exc:
        sectors = {}
        logger.warning("security_master_unavailable", error=str(exc))
        data_warnings.append(
            f"security_master() raised {exc!r}; RSK_SECTOR is inactive for this run"
        )

    return prices_df, all_dates_in_window, trading_days, ca_df, sectors, data_warnings


def _apply_corporate_actions_for_day(ca_df: pl.DataFrame, d: date, ledger: Ledger) -> None:
    """Step 2: apply corporate actions with ex_date == t, and dividend pay_date credits."""
    if len(ca_df) == 0 or "ex_date" not in ca_df.columns:
        return
    day_cas = ca_df.filter(pl.col("ex_date") == d)
    for row in day_cas.iter_rows(named=True):
        ca = CorporateAction(
            symbol=row["symbol"],
            ex_date=d,
            pay_date=row.get("pay_date"),
            action_type=row["action_type"],
            amount=Decimal(str(row["amount"])),
        )
        ledger.apply_corporate_action(ca, d)
    # Also handle pay_date credits
    day_pays = ca_df.filter(
        (pl.col("action_type") == "cash_dividend") &
        (pl.col("pay_date").is_not_null()) &
        (pl.col("pay_date") == d)
    )
    for row in day_pays.iter_rows(named=True):
        ca = CorporateAction(
            symbol=row["symbol"],
            ex_date=row["ex_date"],
            pay_date=d,
            action_type="cash_dividend",
            amount=Decimal(str(row["amount"])),
        )
        ledger.apply_corporate_action(ca, d)


def _execute_pending_orders(
    pending_orders: list[ApprovedOrder],
    bars_today: dict[str, PriceBar],
    prices_df: pl.DataFrame,
    prev_closes: dict[str, Decimal],
    sectors: dict[str, str],
    trading_days: frozenset[date],
    d: date,
    execution_cfg: ExecutionConfig,
    cost_cfg: CostConfig,
    market_cfg: MarketConfig,
    ledger: Ledger,
    blotter: list[dict[str, Any]],
) -> None:
    """Step 3: execute orders queued on t-1 at today's open, before any signal is seen."""
    for order in pending_orders:
        bar = bars_today.get(order.symbol)
        if bar is None:
            blotter.append({
                "date": str(d), "symbol": order.symbol,
                "side": order.side.value, "proposed_qty": order.approved_qty,
                "fill_qty": 0, "fill_price": None, "reason": "NO_BAR",
                "binding_rules": list(order.binding_rules),
            })
            continue
        adv = _compute_adv_20(prices_df, d)
        ctx = _build_market_context(
            d, bars_today, prev_closes, adv, sectors,
            frozenset(bars_today.keys()), frozenset(), trading_days,
        )
        fill = simulate_fill(order, bar, ctx, execution_cfg, cost_cfg, market_cfg)
        if fill.qty > 0:
            ledger.apply_fill(fill, d)
        blotter.append({
            "date": str(d),
            "symbol": fill.symbol,
            "side": fill.side.value,
            "proposed_qty": order.approved_qty,
            "approved_qty": order.approved_qty,
            "fill_qty": fill.qty,
            "fill_price": str(fill.price) if fill.qty > 0 else None,
            "total_cost": str(fill.costs.total_cost),
            "reason": fill.reason,
            "binding_rules": list(order.binding_rules),
        })


def _check_stops_and_kill_switch(
    state: PortfolioState,
    ctx: MarketContext,
    risk_cfg: RiskConfig,
    risk_engine: RiskEngine,
    bars_today: dict[str, PriceBar],
    execution_cfg: ExecutionConfig,
    cost_cfg: CostConfig,
    market_cfg: MarketConfig,
    ledger: Ledger,
    d: date,
) -> None:
    """Step 4: force-exit stop-loss breaches and check the drawdown kill-switch."""
    try:
        stop_orders: list[ApprovedOrder] = []
        _apply_stop_losses(state, ctx, risk_cfg, ledger, stop_orders, d)
        # Execute stops immediately (at today's close for stops)
        for order in stop_orders:
            bar = bars_today.get(order.symbol)
            if bar is not None:
                fill = simulate_fill(
                    order, bar, ctx, execution_cfg, cost_cfg, market_cfg
                )
                if fill.qty > 0:
                    ledger.apply_fill(fill, d)
        # Drift-only breach check (price moves, not trading); the daily
        # monitor (J2) surfaces these. Not yet wired into RunArtifact.
        # Note: check_portfolio() reports breaches, it never raises
        # DrawdownKillSwitch itself -- the actual raise site is
        # RiskEngine.apply(), reached below via construct() during order
        # construction. This except clause is kept as a defensive
        # backstop in case that changes.
        risk_engine.check_portfolio(state, ctx)
    except DrawdownKillSwitch as ksc:
        _flatten_on_kill_switch(
            ksc, state, bars_today, ctx, execution_cfg, cost_cfg, market_cfg, ledger, d
        )


def _rebalance(
    d: date,
    spec: StrategySpec,
    state: PortfolioState,
    ctx: MarketContext,
    bars_today: dict[str, PriceBar],
    closes_today: dict[str, Decimal],
    prices_df: pl.DataFrame,
    signal_fn: Any,
    sizing_cfg: SizingConfig,
    risk_engine: RiskEngine,
    market_cfg: MarketConfig,
    execution_cfg: ExecutionConfig,
    cost_cfg: CostConfig,
    ledger: Ledger,
    pending_orders: list[ApprovedOrder],
) -> None:
    """Steps 5-9: signal, target weights, order construction, and queueing for t+1."""
    # Universe: use all listed symbols (C4 integration point)
    listed_syms = [sym for sym in bars_today.keys() if sym in closes_today]

    # Generate scores
    if signal_fn is not None:
        scores_df = signal_fn(listed_syms, d, prices_df, spec.params)
    else:
        # Default: equal-weight all symbols
        scores_df = pl.DataFrame({
            "symbol": listed_syms,
            "score": [1.0] * len(listed_syms),
        })

    # Select top_n by score
    n = spec.sizing.target_positions
    if len(scores_df) > 0:
        scores_df = scores_df.sort("score", descending=True).head(n)

    # Build target weights
    method = spec.sizing.method
    symbols_to_weight = scores_df["symbol"].to_list()
    scores = scores_df["score"].to_list()

    if method == "equal_weight":
        w = Decimal("1") / Decimal(max(len(symbols_to_weight), 1))
        targets = [
            TargetWeight(sym, w, Decimal(str(sc)))
            for sym, sc in zip(symbols_to_weight, scores, strict=True)
        ]
    elif method == "score_weight":
        total_score = sum(max(float(s), 0) for s in scores) or 1
        targets = [
            TargetWeight(
                sym,
                Decimal(str(round(max(float(sc), 0) / total_score, 8))),
                Decimal(str(sc)),
            )
            for sym, sc in zip(symbols_to_weight, scores, strict=True)
        ]
    else:
        raise UnsupportedSizingError(
            f"SizingDef.method={method!r} is not implemented by the engine. A run "
            "must never report a sizing method it did not apply. Use 'equal_weight' "
            "or 'score_weight'."
        )

    # ── 8. Construct orders ───────────────────────────────────────────────
    # RiskEngine.apply() -- called from within construct() and again
    # below for each of its orders -- is the actual raise site for
    # DrawdownKillSwitch (not check_portfolio() in _check_stops_and_kill_switch);
    # a real drawdown breach reached only through real data in testing
    # (synthetic fixtures never moved enough to trigger it) surfaced
    # that this call site had no matching except, so the kill switch
    # crashed the backtest instead of flattening positions.
    try:
        result = construct(targets, state, ctx, risk_engine, sizing_cfg, market_cfg)

        # ── 9. Queue approved orders for t+1 ────────────────────────────
        for order in result.orders:
            decision = risk_engine.apply(order, state, ctx)
            if decision.approved_qty > 0:
                approved = ApprovedOrder(
                    symbol=order.symbol,
                    side=order.side,
                    approved_qty=decision.approved_qty,
                    ref_price=order.ref_price,
                    trade_date=d + timedelta(days=1),  # execute t+1
                    binding_rules=decision.binding_rules,
                    notes=decision.notes,
                )
                pending_orders.append(approved)
    except DrawdownKillSwitch as ksc:
        _flatten_on_kill_switch(
            ksc, state, bars_today, ctx, execution_cfg, cost_cfg, market_cfg, ledger, d
        )


def _snapshot_day(
    d: date,
    ledger: Ledger,
    closes_today: dict[str, Decimal],
    equity_curve: list[dict[str, Any]],
    positions_history: list[dict[str, Any]],
) -> None:
    """Step 10: record equity-curve and positions-history rows for the day."""
    state = ledger.state
    positions_value = sum(
        Decimal(pos.qty) * closes_today.get(sym, pos.avg_cost)
        for sym, pos in state.positions.items()
    )
    nav = state.nav
    drawdown = _ZERO
    if state.peak_nav > 0:
        drawdown = (state.peak_nav - nav) / state.peak_nav

    equity_curve.append({
        "date": str(d),
        "cash": str(state.cash),
        "positions_value": str(positions_value),
        "nav": str(nav),
        "drawdown": str(drawdown),
        "peak_nav": str(state.peak_nav),
    })
    for sym, pos in state.positions.items():
        price = closes_today.get(sym, pos.avg_cost)
        positions_history.append({
            "date": str(d),
            "symbol": sym,
            "qty": pos.qty,
            "avg_cost": str(pos.avg_cost),
            "price": str(price),
            "unrealised_pnl": str(
                Decimal(pos.qty) * (price - pos.avg_cost)
            ),
        })


def _compute_summary_metrics(
    ledger: Ledger,
    cfg: BacktestRunConfig,
    window: DateWindow,
    blotter: list[dict[str, Any]],
    positions_history: list[dict[str, Any]],
) -> dict[str, Any]:
    final_state = ledger.state
    initial = cfg.initial_capital
    final_nav = final_state.nav
    total_return = (final_nav - initial) / initial if initial else _ZERO
    return {
        "initial_capital": str(initial),
        "final_nav": str(final_nav),
        "total_return": str(total_return.quantize(Decimal("0.0001"), ROUND_HALF_UP)),
        "realised_pnl": str(final_state.realised_pnl),
        "total_costs": str(ledger.snapshot(window.end).total_costs),
        "n_trades": str(sum(1 for b in blotter if b.get("fill_qty", 0) > 0)),
        "max_positions": str(
            max(
                (
                    len([p for p in positions_history if p["date"] == d2])
                    for d2 in {p["date"] for p in positions_history}
                ),
                default=0,
            )
            if positions_history
            else 0
        ),
    }


def _build_assumptions(
    cfg: BacktestRunConfig,
    execution_cfg: ExecutionConfig,
    ledger_cfg: LedgerConfig,
    tax_cfg: TaxConfig,
    cost_cfg: CostConfig,
    data_warnings: list[str],
) -> dict[str, Any]:
    # Every assumption that could flatter the result, recorded against this
    # run rather than the currently-loaded config (which may have moved on
    # by the time a tearsheet is rendered). See docs/tasks/H2-tearsheet-reporting.md §3.
    return {
        "slippage_model": execution_cfg.slippage_model,
        "impact_k": str(execution_cfg.impact_k),
        "max_participation_pct": str(execution_cfg.max_participation_pct),
        "unfilled_policy": execution_cfg.unfilled_policy,
        "delisting_haircut_pct": str(cfg.delisting_haircut_pct),
        "settlement_days": ledger_cfg.settlement_days,
        "cost_basis_method": ledger_cfg.cost_basis_method,
        "dividend_withholding_rate": str(tax_cfg.dividend_withholding_rate),
        "min_commission_basis": cost_cfg.min_commission_basis,
        "commission_rate": str(cost_cfg.commission_rate),
        "commission_min_thb": str(cost_cfg.commission_min_thb),
        "cost_source_note": cost_cfg.source_note,
        "cost_verified_on": cost_cfg.verified_on.isoformat(),
        "initial_capital": str(cfg.initial_capital),
        "execution_timing": cfg.execution_timing,
        "signal_lag_days": cfg.signal_lag_days,
        "seed": cfg.seed,
        "data_warnings": data_warnings,
    }


def _build_manifest(
    run_id: str,
    spec: StrategySpec,
    spec_h: str,
    config_hash: str,
    data_snapshot_hash: str,
) -> dict[str, Any]:
    # run_id encodes spec_hash/config_hash/data_snapshot_hash but does not let a
    # reader recover them (it is a one-way hash) -- a manifest persists them
    # verbatim alongside the verbatim hypothesis, for H2 (tearsheet) and H3
    # (run compare), neither of which have the live spec/config objects at
    # render time.
    return {
        "run_id": run_id,
        "spec_hash": spec_h,
        "config_hash": config_hash,
        "data_snapshot_hash": data_snapshot_hash,
        "spec_fields": {
            "id": spec.id,
            "version": spec.version,
            "hypothesis": spec.hypothesis,
            "theme": spec.effective_theme(),
            "universe": spec.universe,
            "params": spec.params,
            "param_grid": spec.param_grid,
        },
        "config_fields": {},
        "data_table_stats": {},
    }


def _write_run_artifacts(
    run_dir: Path,
    metrics: dict[str, Any],
    assumptions: dict[str, Any],
    manifest: dict[str, Any],
    equity_curve: list[dict[str, Any]],
    blotter: list[dict[str, Any]],
) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)

    (run_dir / "metrics.json").write_text(
        json.dumps(metrics, sort_keys=True, indent=2), encoding="utf-8"
    )
    (run_dir / "environment.json").write_text(
        json.dumps(_environment_info(), sort_keys=True, indent=2), encoding="utf-8"
    )
    (run_dir / "assumptions.json").write_text(
        json.dumps(assumptions, sort_keys=True, indent=2), encoding="utf-8"
    )
    (run_dir / "manifest.json").write_text(
        json.dumps(manifest, sort_keys=True, indent=2, default=str), encoding="utf-8"
    )

    # Write equity curve as parquet via polars
    if equity_curve:
        ec_df = pl.DataFrame(equity_curve)
        ec_df.write_parquet(str(run_dir / "equity_curve.parquet"))

    if blotter:
        bl_df = pl.DataFrame([
            {k: (str(v) if isinstance(v, list) else v) for k, v in row.items()}
            for row in blotter
        ])
        bl_df.write_parquet(str(run_dir / "blotter.parquet"))


def run_backtest(
    spec: StrategySpec,
    window: DateWindow,
    cfg: BacktestRunConfig,
    execution_cfg: ExecutionConfig,
    cost_cfg: CostConfig,
    market_cfg: MarketConfig,
    risk_cfg: RiskConfig,
    sizing_cfg: SizingConfig,
    ledger_cfg: LedgerConfig,
    tax_cfg: TaxConfig,
    reader: Any,   # AsOfReader protocol
    runs_dir: Path,
    config_hash: str = "",
    signal_fn: Any = None,  # optional: callable(symbols, as_of, prices_df, params) -> pl.DataFrame
) -> RunArtifact:
    """Run a full backtest and return an immutable RunArtifact.

    The `reader` must implement the AsOfReader protocol. The `signal_fn`
    is optional: if provided, it must return a DataFrame with columns
    ['symbol', 'score']; if not provided, equal-weight is used.
    """
    if cost_cfg.min_commission_basis != "per_trade":
        raise UnsupportedCostConfigError(
            f"CostConfig.min_commission_basis={cost_cfg.min_commission_basis!r} is not "
            "wired into the engine: execution.py's simulate_fill calls cost_of_side "
            "per order, which applies the per-trade minimum only and silently skips "
            "the per-day minimum. Use 'per_trade', or aggregate fills yourself with "
            "mqf.market.costs.cost_of_day outside the engine."
        )

    ledger = Ledger(cfg.initial_capital, ledger_cfg, tax_cfg)
    risk_engine = RiskEngine(risk_cfg, cost_cfg, market_cfg)

    prices_df, all_dates_in_window, trading_days, ca_df, sectors, data_warnings = (
        _load_backtest_data(reader, window)
    )

    equity_curve: list[dict[str, Any]] = []
    blotter: list[dict[str, Any]] = []
    positions_history: list[dict[str, Any]] = []

    # pending_orders: ApprovedOrders queued for next-day execution
    pending_orders: list[ApprovedOrder] = []
    prev_rebalance: date | None = None
    prev_closes: dict[str, Decimal] = {}

    for d in all_dates_in_window:
        # Settle T+2 cash
        ledger.settle_cash(d)

        # ── 1. Mark to market ─────────────────────────────────────────────
        bars_today = _prices_df_to_bars(prices_df, d)
        closes_today = {sym: bar.close for sym, bar in bars_today.items()}
        if closes_today:
            ledger.mark_to_market(closes_today, d)

        # ── 2. Corporate actions for ex_date == t ─────────────────────────
        _apply_corporate_actions_for_day(ca_df, d, ledger)

        # ── 3. Execute pending orders at today's open ─────────────────────
        _execute_pending_orders(
            pending_orders, bars_today, prices_df, prev_closes, sectors,
            trading_days, d, execution_cfg, cost_cfg, market_cfg, ledger, blotter,
        )
        pending_orders.clear()

        # ── 4. Check stops / drawdown ─────────────────────────────────────
        state = ledger.state
        adv_map = _compute_adv_20(prices_df, d)
        ctx = _build_market_context(
            d, bars_today, prev_closes, adv_map, sectors,
            frozenset(bars_today.keys()), frozenset(), trading_days,
        )
        _check_stops_and_kill_switch(
            state, ctx, risk_cfg, risk_engine, bars_today,
            execution_cfg, cost_cfg, market_cfg, ledger, d,
        )

        # ── 5-9. Rebalance: signal, target weights, orders ─────────────────
        if _is_rebalance_day(d, spec, prev_rebalance):
            prev_rebalance = d
            state = ledger.state
            _rebalance(
                d, spec, state, ctx, bars_today, closes_today, prices_df,
                signal_fn, sizing_cfg, risk_engine, market_cfg,
                execution_cfg, cost_cfg, ledger, pending_orders,
            )

        # ── 10. Snapshot ──────────────────────────────────────────────────
        _snapshot_day(d, ledger, closes_today, equity_curve, positions_history)

        prev_closes = dict(closes_today)

    # ── Compute summary metrics ───────────────────────────────────────────
    metrics = _compute_summary_metrics(ledger, cfg, window, blotter, positions_history)

    # Write artifacts to disk
    data_snapshot_hash = reader.snapshot_hash() if hasattr(reader, "snapshot_hash") else "no_store"
    spec_h = spec.spec_hash()
    run_id = _make_run_id(spec_h, config_hash, data_snapshot_hash, window)
    run_dir = runs_dir / run_id

    assumptions = _build_assumptions(
        cfg, execution_cfg, ledger_cfg, tax_cfg, cost_cfg, data_warnings
    )
    manifest = _build_manifest(run_id, spec, spec_h, config_hash, data_snapshot_hash)
    _write_run_artifacts(run_dir, metrics, assumptions, manifest, equity_curve, blotter)

    return RunArtifact(
        run_id=run_id,
        spec_hash=spec_h,
        config_hash=config_hash,
        data_snapshot_hash=data_snapshot_hash,
        equity_curve=equity_curve,
        blotter=blotter,
        positions_history=positions_history,
        metrics=metrics,
        environment=_environment_info(),
        assumptions=assumptions,
        run_dir=run_dir,
    )
