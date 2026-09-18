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
from mqf.backtest.types import CorporateAction, DateWindow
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
from mqf.market.types import MarketContext, PriceBar, Side
from mqf.risk.engine import DrawdownKillSwitch, RiskEngine
from mqf.risk.types import ApprovedOrder, PortfolioState
from mqf.strategy.spec import StrategySpec

_CENT = Decimal("0.01")
_ZERO = Decimal("0")


class UnsupportedCostConfigError(ValueError):
    """Raised when CostConfig asks for behaviour the engine cannot deliver."""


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

    import random
    random.seed(cfg.seed)

    ledger = Ledger(cfg.initial_capital, ledger_cfg, tax_cfg)
    risk_engine = RiskEngine(risk_cfg, cost_cfg, market_cfg)

    # Warm-up: start fetching data before the window to build features
    lookback_buffer = 90  # days; enough for 63-day features
    fetch_start = window.start - timedelta(days=lookback_buffer)

    # Load all price data for the window
    prices_df = reader.prices(None, fetch_start, window.end, window.end)
    # AsOfReader.prices() returns `trade_date` (see AsOfReader protocol); the
    # rest of this loop filters on `date` throughout. Normalize once here so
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
    try:
        sm = reader.security_master(window.end)
        sectors: dict[str, str] = {}
        if "symbol" in sm.columns and "sector" in sm.columns:
            for row in sm.iter_rows(named=True):
                sectors[row["symbol"]] = row.get("sector", "UNKNOWN")
    except Exception:
        sectors = {}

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
        if len(ca_df) > 0 and "ex_date" in ca_df.columns:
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

        # ── 3. Execute pending orders at today's open ─────────────────────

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

        # Clear pending after execution
        pending_orders.clear()

        # ── 4. Check stops / drawdown ─────────────────────────────────────
        state = ledger.state
        adv_map = _compute_adv_20(prices_df, d)
        ctx = _build_market_context(
            d, bars_today, prev_closes, adv_map, sectors,
            frozenset(bars_today.keys()), frozenset(), trading_days,
        )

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

        # ── 5-7. Rebalance: generate signal and target weights ────────────
        if _is_rebalance_day(d, spec, prev_rebalance):
            prev_rebalance = d
            state = ledger.state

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
            from mqf.backtest.types import TargetWeight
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
                # inverse_vol — placeholder: equal weight until vol feature available
                w = Decimal("1") / Decimal(max(len(symbols_to_weight), 1))
                targets = [
                    TargetWeight(sym, w, Decimal(str(sc)))
                    for sym, sc in zip(symbols_to_weight, scores, strict=True)
                ]

            # ── 8. Construct orders ───────────────────────────────────────
            # RiskEngine.apply() -- called from within construct() and again
            # below for each of its orders -- is the actual raise site for
            # DrawdownKillSwitch (not check_portfolio() above); a real
            # drawdown breach reached only through real data in testing
            # (synthetic fixtures never moved enough to trigger it) surfaced
            # that this call site had no matching except, so the kill switch
            # crashed the backtest instead of flattening positions.
            try:
                result = construct(targets, state, ctx, risk_engine, sizing_cfg, market_cfg)

                # ── 9. Queue approved orders for t+1 ─────────────────────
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

        # ── 10. Snapshot ──────────────────────────────────────────────────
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

        prev_closes = dict(closes_today)

    # ── Compute summary metrics ───────────────────────────────────────────
    final_state = ledger.state
    initial = cfg.initial_capital
    final_nav = final_state.nav
    total_return = (final_nav - initial) / initial if initial else _ZERO
    metrics: dict[str, Any] = {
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

    # Write artifacts to disk
    data_snapshot_hash = reader.snapshot_hash() if hasattr(reader, "snapshot_hash") else "no_store"
    spec_h = spec.spec_hash()
    run_id = _make_run_id(spec_h, config_hash, data_snapshot_hash, window)

    run_dir = runs_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    # Every assumption that could flatter the result, recorded against this
    # run rather than the currently-loaded config (which may have moved on
    # by the time a tearsheet is rendered). See docs/tasks/H2-tearsheet-reporting.md §3.
    assumptions: dict[str, Any] = {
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
    }

    (run_dir / "metrics.json").write_text(
        json.dumps(metrics, sort_keys=True, indent=2), encoding="utf-8"
    )
    (run_dir / "environment.json").write_text(
        json.dumps(_environment_info(), sort_keys=True, indent=2), encoding="utf-8"
    )
    (run_dir / "assumptions.json").write_text(
        json.dumps(assumptions, sort_keys=True, indent=2), encoding="utf-8"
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
