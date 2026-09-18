"""H2 — Tearsheet reporting.

Renders one persisted `mqf.backtest.engine` run (``runs/<run_id>/``) into a
self-contained Markdown and HTML report. See docs/tasks/H2-tearsheet-reporting.md
for the section order and why it is fixed: out-of-sample evidence first and
largest, in-sample last and labelled "not evidence" — the ordering is a risk
control, not a styling choice, and both renderers below share it.

Known simplifications, stated rather than papered over:

1. **Single-run scope.** This renders one backtest run, not a gauntlet. The
   regime-split, parameter-robustness, and baseline sections populate from a
   matching gate verdict (Epic G) when the strategy registry has one whose
   ``(spec_hash, config_hash, data_snapshot_hash)`` all equal this run's own —
   otherwise those sections say plainly that this run was not gated, rather
   than fabricating a robustness surface a single run cannot produce.
2. **Trade P&L and holding-period stats are unavailable.** The engine's
   blotter (`mqf.backtest.engine`) records ``fill_qty``/``total_cost``, not
   the ``gross_pnl``/``holding_days`` columns H1's `compute_metrics` looks
   for — no per-trade realised P&L or holding period is tracked yet. Hit
   rate, avg win/loss, and holding days render as "not tracked", never as 0.
3. **Sector exposure is unavailable.** No sector/industry classification is
   persisted to a run artifact. Reported as "not tracked".
4. **Charts are hand-rolled inline SVG** — no matplotlib dependency, so the
   HTML is self-contained by construction with no base64 image step.
5. **Benchmark overlay is best-effort.** If the store has no
   `reporting.benchmark_symbol` price series, the equity curve renders
   without it and the report says so, instead of failing the whole tearsheet.
"""

from __future__ import annotations

import html as _html
import json
import math
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import polars as pl

from mqf.config.schema import MetricsConfig as AppMetricsConfig
from mqf.config.schema import ReportingConfig
from mqf.reporting.metrics import MetricsConfig, PerformanceMetrics, compute_metrics

# Mirrors the `assumptions` dict `mqf.backtest.engine.run_backtest` always
# writes to `<run_dir>/assumptions.json` — H2 requirement 3's "every item".
REQUIRED_ASSUMPTION_KEYS: tuple[str, ...] = (
    "slippage_model",
    "impact_k",
    "max_participation_pct",
    "unfilled_policy",
    "delisting_haircut_pct",
    "settlement_days",
    "cost_basis_method",
    "dividend_withholding_rate",
    "min_commission_basis",
    "commission_rate",
    "commission_min_thb",
    "cost_source_note",
    "cost_verified_on",
    "initial_capital",
    "execution_timing",
    "signal_lag_days",
    "seed",
    "data_warnings",
)

class TearsheetError(RuntimeError):
    """Raised when a run directory is missing what a tearsheet needs to render."""


# ---------------------------------------------------------------------------
# Loading a run's persisted artifacts
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RunBundle:
    """Everything read off disk for one `runs/<run_id>/` directory."""

    run_id: str
    run_dir: Path
    equity_curve: pl.DataFrame
    blotter: pl.DataFrame
    metrics_json: dict[str, Any]
    environment_json: dict[str, Any]
    assumptions_json: dict[str, Any]
    manifest: dict[str, Any]

    @property
    def spec_fields(self) -> dict[str, Any]:
        result = self.manifest.get("spec_fields", {})
        return result if isinstance(result, dict) else {}

    @property
    def spec_hash(self) -> str:
        return str(self.manifest.get("spec_hash", ""))

    @property
    def config_hash(self) -> str:
        return str(self.manifest.get("config_hash", ""))

    @property
    def data_snapshot_hash(self) -> str:
        return str(self.manifest.get("data_snapshot_hash", ""))

    @property
    def hypothesis(self) -> str:
        return str(self.spec_fields.get("hypothesis", ""))

    @property
    def strategy_id(self) -> str:
        return str(self.spec_fields.get("id", ""))

    @property
    def strategy_version(self) -> int:
        value = self.spec_fields.get("version")
        return int(value) if value is not None else 0


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    loaded: Any = json.loads(path.read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, dict) else {}


def _load_equity_curve(path: Path) -> pl.DataFrame:
    empty = pl.DataFrame({
        "date": pl.Series([], dtype=pl.Date),
        "nav": pl.Series([], dtype=pl.Float64),
        "cash": pl.Series([], dtype=pl.Float64),
        "positions_value": pl.Series([], dtype=pl.Float64),
        "drawdown": pl.Series([], dtype=pl.Float64),
    })
    if not path.exists():
        return empty
    df = pl.read_parquet(path)
    if df.is_empty():
        return empty
    exprs = [pl.col("date").str.strptime(pl.Date, "%Y-%m-%d")]
    for col in ("nav", "cash", "positions_value", "drawdown", "peak_nav"):
        if col in df.columns:
            exprs.append(pl.col(col).cast(pl.Float64, strict=False))
    return df.with_columns(exprs).sort("date")


def _load_blotter(path: Path) -> pl.DataFrame:
    """Load the engine's blotter and normalise it to H1's `compute_metrics` schema.

    See module docstring simplification 2: `gross_pnl` and `holding_days`
    have no source column and are deliberately left absent rather than
    invented, so `compute_metrics` reports those specific stats as
    unavailable instead of silently computing zero.
    """
    if not path.exists():
        return pl.DataFrame()
    df = pl.read_parquet(path)
    if df.is_empty():
        return df
    exprs = []
    if "fill_qty" in df.columns:
        qty = pl.col("fill_qty").cast(pl.Int64, strict=False)
        exprs.append(qty.alias("qty"))
        exprs.append((qty > 0).fill_null(False).alias("is_filled"))
    if "fill_price" in df.columns:
        exprs.append(pl.col("fill_price").cast(pl.Float64, strict=False))
    if "total_cost" in df.columns:
        exprs.append(pl.col("total_cost").cast(pl.Float64, strict=False).alias("cost_thb"))
    out = df.with_columns(exprs) if exprs else df
    if "date" in out.columns and out["date"].dtype != pl.Date:
        out = out.with_columns(pl.col("date").str.strptime(pl.Date, "%Y-%m-%d"))
    return out


def load_run_bundle(run_dir: Path) -> RunBundle:
    """Load every artifact `mqf.backtest.engine.run_backtest` persisted for `run_dir`."""
    if not run_dir.exists() or not run_dir.is_dir():
        raise TearsheetError(f"run directory not found: {run_dir}")
    return RunBundle(
        run_id=run_dir.name,
        run_dir=run_dir,
        equity_curve=_load_equity_curve(run_dir / "equity_curve.parquet"),
        blotter=_load_blotter(run_dir / "blotter.parquet"),
        metrics_json=_read_json(run_dir / "metrics.json"),
        environment_json=_read_json(run_dir / "environment.json"),
        assumptions_json=_read_json(run_dir / "assumptions.json"),
        manifest=_read_json(run_dir / "manifest.json"),
    )


# ---------------------------------------------------------------------------
# Best-effort enrichment: gate verdict + benchmark
# ---------------------------------------------------------------------------


def _load_gate_verdict(bundle: RunBundle, store_path: Path | None) -> dict[str, Any] | None:
    """The registry's verdict for this run's exact spec/config/data hashes, or None.

    None means "not yet gated" — deliberately returned whenever the
    registry's most recent verdict does not match this run exactly (a
    different config or data snapshot), so a tearsheet never attributes
    another run's gate result to this one.
    """
    if store_path is None or not bundle.strategy_id:
        return None
    try:
        from mqf.validation.registry import StrategyRegistry

        registry = StrategyRegistry(store_path)
        entry = registry.get(bundle.strategy_id, bundle.strategy_version)
    except Exception:
        return None
    if entry is None or entry.last_verdict_json is None:
        return None
    verdict_json = entry.last_verdict_json
    matches = (
        verdict_json.get("spec_hash") == bundle.spec_hash
        and verdict_json.get("config_hash") == bundle.config_hash
        and verdict_json.get("data_snapshot_hash") == bundle.data_snapshot_hash
    )
    return verdict_json if matches else None


def _load_benchmark(
    benchmark_symbol: str, store_path: Path | None, start: date, end: date
) -> pl.DataFrame | None:
    """Best-effort SET benchmark curve; None (never an exception) if unavailable."""
    if store_path is None or not store_path.exists():
        return None
    try:
        from mqf.data.store.reader import DuckDBAsOfReader

        reader = DuckDBAsOfReader(store_path, read_only=True)
        df = reader.prices([benchmark_symbol], start, end, end)
    except Exception:
        return None
    if df.is_empty() or "trade_date" not in df.columns or "close" not in df.columns:
        return None
    return (
        df.select(pl.col("trade_date").alias("date"), pl.col("close").cast(pl.Float64).alias("nav"))
        .sort("date")
    )


# ---------------------------------------------------------------------------
# Derived series (charts + monthly table)
# ---------------------------------------------------------------------------


def _daily_returns(navs: list[float]) -> list[float]:
    return [navs[i] / navs[i - 1] - 1.0 for i in range(1, len(navs)) if navs[i - 1]]


def _underwater(navs: list[float]) -> list[float]:
    if not navs:
        return []
    peak = navs[0]
    out = []
    for nav in navs:
        peak = max(peak, nav)
        out.append((nav - peak) / peak if peak else 0.0)
    return out


def _rolling_sharpe(returns: list[float], window: int, trading_days: int) -> list[float | None]:
    out: list[float | None] = [None] * len(returns)
    for i in range(window - 1, len(returns)):
        chunk = returns[i - window + 1 : i + 1]
        mean_r = sum(chunk) / window
        var = sum((r - mean_r) ** 2 for r in chunk) / (window - 1)
        std = var**0.5
        out[i] = (mean_r / std) * (trading_days**0.5) if std > 0 else None
    return out


def _monthly_returns(dates: list[date], navs: list[float]) -> dict[tuple[int, int], float]:
    """Simple return per calendar month, chained from the last nav of the prior month."""
    if len(dates) < 2:
        return {}
    month_end_nav: dict[tuple[int, int], float] = {}
    order: list[tuple[int, int]] = []
    for d, nav in zip(dates, navs, strict=True):
        key = (d.year, d.month)
        if key not in month_end_nav:
            order.append(key)
        month_end_nav[key] = nav
    result: dict[tuple[int, int], float] = {}
    prev_nav = navs[0]
    for key in order:
        nav = month_end_nav[key]
        result[key] = nav / prev_nav - 1.0 if prev_nav else 0.0
        prev_nav = nav
    return result


def _cumulative_cost_vs_gross(
    dates: list[date], navs: list[float], blotter: pl.DataFrame
) -> tuple[list[float], list[float]]:
    """Cumulative cost and cumulative gross return, both as a fraction of starting nav."""
    if not navs or navs[0] == 0:
        return [], []
    nav0 = navs[0]
    cum_cost_by_date: dict[date, float] = {}
    if not blotter.is_empty() and "cost_thb" in blotter.columns and "date" in blotter.columns:
        costs = (
            blotter.select("date", "cost_thb")
            .fill_null(0.0)
            .group_by("date")
            .agg(pl.col("cost_thb").sum())
            .sort("date")
        )
        running = 0.0
        for row in costs.iter_rows(named=True):
            running += float(row["cost_thb"] or 0.0)
            cum_cost_by_date[row["date"]] = running
    cum_cost: list[float] = []
    cum_gross: list[float] = []
    running_cost = 0.0
    for d, nav in zip(dates, navs, strict=True):
        if d in cum_cost_by_date:
            running_cost = cum_cost_by_date[d]
        cost_frac = running_cost / nav0
        net_frac = nav / nav0 - 1.0
        cum_cost.append(cost_frac)
        cum_gross.append(net_frac + cost_frac)
    return cum_cost, cum_gross


# ---------------------------------------------------------------------------
# Inline SVG charts — no external dependency, no network reference
# ---------------------------------------------------------------------------

_PALETTE = ("#1f6feb", "#e5534b", "#2da44e", "#9a6700", "#8250df")


def _fmt(x: float) -> str:
    return f"{x:.4g}"


def _svg_line_chart(
    *,
    title: str,
    y_label: str,
    series: list[tuple[str, list[float | None]]],
    width: int = 760,
    height: int = 260,
) -> str:
    """A minimal multi-series line chart, axes + legend, as a standalone <svg>."""
    pad_l, pad_r, pad_t, pad_b = 56, 16, 34, 30
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b

    values = [v for _, vals in series for v in vals if v is not None and not math.isnan(v)]
    n = max((len(vals) for _, vals in series), default=0)
    if not values or n < 2:
        return (
            f'<svg viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg" '
            f'role="img" aria-label="{_html.escape(title)}: insufficient data">'
            f'<text x="{width / 2}" y="{height / 2}" text-anchor="middle" font-size="12">'
            f"{_html.escape(title)}: insufficient data</text></svg>"
        )
    y_min, y_max = min(values), max(values)
    if y_min == y_max:
        y_min, y_max = y_min - 1.0, y_max + 1.0
    span = y_max - y_min

    def px(i: int) -> float:
        return pad_l + (i / (n - 1)) * plot_w

    def py(v: float) -> float:
        return pad_t + plot_h - ((v - y_min) / span) * plot_h

    parts = [
        f'<svg viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg" '
        f'role="img" aria-label="{_html.escape(title)}">',
        f'<text x="{pad_l}" y="16" font-size="13" font-weight="600">{_html.escape(title)}</text>',
        f'<text x="8" y="{pad_t - 8}" font-size="10" fill="#57606a">{_html.escape(y_label)}</text>',
        f'<line x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{pad_t + plot_h}" stroke="#d0d7de"/>',
        f'<line x1="{pad_l}" y1="{pad_t + plot_h}" x2="{pad_l + plot_w}" y2="{pad_t + plot_h}" '
        f'stroke="#d0d7de"/>',
    ]
    # y-axis ticks (min, mid, max)
    for frac in (0.0, 0.5, 1.0):
        v = y_min + frac * span
        y = py(v)
        parts.append(
            f'<line x1="{pad_l - 4}" y1="{y:.1f}" x2="{pad_l}" y2="{y:.1f}" stroke="#d0d7de"/>'
        )
        parts.append(
            f'<text x="{pad_l - 8}" y="{y + 3:.1f}" font-size="9" text-anchor="end" '
            f'fill="#57606a">{_fmt(v)}</text>'
        )
    # zero line, if in range
    if y_min < 0 < y_max:
        y0 = py(0.0)
        parts.append(
            f'<line x1="{pad_l}" y1="{y0:.1f}" x2="{pad_l + plot_w}" y2="{y0:.1f}" '
            f'stroke="#d0d7de" stroke-dasharray="3,3"/>'
        )

    for idx, (name, vals) in enumerate(series):
        color = _PALETTE[idx % len(_PALETTE)]
        points = [
            f"{px(i):.1f},{py(v):.1f}"
            for i, v in enumerate(vals)
            if v is not None and not math.isnan(v)
        ]
        if len(points) >= 2:
            parts.append(
                f'<polyline fill="none" stroke="{color}" stroke-width="1.6" '
                f'points="{" ".join(points)}"/>'
            )
        # legend entry
        ly = pad_t + idx * 13
        parts.append(
            f'<rect x="{width - pad_r - 90}" y="{ly}" width="10" height="3" fill="{color}"/>'
        )
        parts.append(
            f'<text x="{width - pad_r - 76}" y="{ly + 4}" font-size="10">'
            f"{_html.escape(name)}</text>"
        )
    parts.append("</svg>")
    return "".join(parts)


def _heat_color(value: float, vmax: float) -> str:
    if vmax <= 0 or math.isnan(value):
        return "#e1e4e8"
    frac = min(1.0, abs(value) / vmax)
    if value >= 0:
        # white -> green
        r, g, b = 255 - int(frac * 175), 255 - int(frac * 65), 255 - int(frac * 175)
    else:
        # white -> red
        r, g, b = 255 - int(frac * 30), 255 - int(frac * 175), 255 - int(frac * 175)
    return f"#{r:02x}{g:02x}{b:02x}"


def _svg_monthly_heatmap(monthly: dict[tuple[int, int], float], *, title: str) -> str:
    if not monthly:
        return (
            f'<svg viewBox="0 0 400 60" xmlns="http://www.w3.org/2000/svg" role="img" '
            f'aria-label="{_html.escape(title)}: no data">'
            f'<text x="10" y="30" font-size="12">{_html.escape(title)}: no data</text></svg>'
        )
    years = sorted({y for y, _m in monthly})
    cell = 34
    pad_l, pad_t = 46, 30
    width = pad_l + 12 * cell + 10
    height = pad_t + len(years) * cell + 10
    vmax = max((abs(v) for v in monthly.values()), default=0.0) or 1.0
    parts = [
        f'<svg viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg" '
        f'role="img" aria-label="{_html.escape(title)}">',
        f'<text x="8" y="16" font-size="13" font-weight="600">{_html.escape(title)} '
        f'(monthly return, %, net)</text>',
    ]
    for m in range(1, 13):
        x = pad_l + (m - 1) * cell
        parts.append(
            f'<text x="{x + cell / 2}" y="{pad_t - 6}" font-size="9" '
            f'text-anchor="middle">{m:02d}</text>'
        )
    for row, y_year in enumerate(years):
        y = pad_t + row * cell
        parts.append(f'<text x="{pad_l - 6}" y="{y + cell / 2 + 3}" font-size="10" '
                      f'text-anchor="end">{y_year}</text>')
        for m in range(1, 13):
            key = (y_year, m)
            x = pad_l + (m - 1) * cell
            if key in monthly:
                v = monthly[key]
                fill = _heat_color(v, vmax)
                parts.append(
                    f'<rect x="{x}" y="{y}" width="{cell - 2}" height="{cell - 2}" fill="{fill}" '
                    f'stroke="#d0d7de"/>'
                )
                parts.append(
                    f'<text x="{x + cell / 2 - 1}" y="{y + cell / 2 + 3}" font-size="8" '
                    f'text-anchor="middle">{v * 100:.1f}</text>'
                )
            else:
                parts.append(
                    f'<rect x="{x}" y="{y}" width="{cell - 2}" height="{cell - 2}" fill="#f6f8fa" '
                    f'stroke="#eaeef2"/>'
                )
    parts.append("</svg>")
    return "".join(parts)


# ---------------------------------------------------------------------------
# Section content
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TearsheetResult:
    run_id: str
    markdown: str
    html: str


def _fmt_pct(x: float, *, digits: int = 2) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "n/a"
    return f"{x * 100:.{digits}f}%"


def _fmt_num(x: Any, *, digits: int = 4) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "n/a"
    if isinstance(x, float):
        return f"{x:.{digits}f}"
    return str(x)


def render_tearsheet(
    run_dir: Path,
    *,
    reporting_cfg: ReportingConfig | None = None,
    app_metrics_cfg: AppMetricsConfig | None = None,
    store_path: Path | None = None,
) -> TearsheetResult:
    """Render a run's tearsheet. Raises `TearsheetError` if `run_dir` doesn't exist."""
    reporting_cfg = reporting_cfg or ReportingConfig()
    app_metrics_cfg = app_metrics_cfg or AppMetricsConfig()
    bundle = load_run_bundle(run_dir)

    metrics_cfg = MetricsConfig(
        risk_free_rate=float(app_metrics_cfg.risk_free_rate),
        trading_days_per_year=app_metrics_cfg.trading_days_per_year,
        turnover_definition=app_metrics_cfg.turnover_definition,
    )

    ec = bundle.equity_curve
    dates: list[date] = ec["date"].to_list() if not ec.is_empty() else []
    navs: list[float] = ec["nav"].to_list() if not ec.is_empty() else []

    benchmark: pl.DataFrame | None = None
    if dates:
        benchmark = _load_benchmark(reporting_cfg.benchmark_symbol, store_path, dates[0], dates[-1])
    perf = compute_metrics(bundle.equity_curve, bundle.blotter, metrics_cfg, benchmark)

    verdict = _load_gate_verdict(bundle, store_path)

    charts = _build_charts(bundle, dates, navs, benchmark, metrics_cfg)
    monthly = _monthly_returns(dates, navs)

    md = _render_markdown(bundle, perf, verdict, monthly)
    out_html = _render_html(bundle, perf, verdict, monthly, charts)
    return TearsheetResult(run_id=bundle.run_id, markdown=md, html=out_html)


@dataclass
class _Charts:
    equity: str
    drawdown: str
    monthly_heatmap: str
    rolling_sharpe: str
    exposure: str
    cost_vs_gross: str


def _build_charts(
    bundle: RunBundle,
    dates: list[date],
    navs: list[float],
    benchmark: pl.DataFrame | None,
    metrics_cfg: MetricsConfig,
) -> _Charts:
    returns = _daily_returns(navs)
    series: list[tuple[str, list[float | None]]] = [("strategy (net)", list(navs))]
    if benchmark is not None and not benchmark.is_empty():
        bench_map = dict(zip(benchmark["date"].to_list(), benchmark["nav"].to_list(), strict=True))
        bench_norm: list[float | None] = []
        first: float | None = None
        for d in dates:
            v = bench_map.get(d)
            if v is not None and first is None:
                first = v
            bench_norm.append((v / first * navs[0]) if v is not None and first else None)
        series.append((f"{bundle.spec_fields.get('universe', 'benchmark')} benchmark", bench_norm))
    equity_chart = _svg_line_chart(title="Equity curve (net asset value, THB)", y_label="NAV (THB)",
                                    series=series)

    underwater = _underwater(navs)
    dd_chart = _svg_line_chart(
        title="Underwater drawdown (net)", y_label="Drawdown (fraction)",
        series=[("drawdown", list(underwater))],
    )

    monthly = _monthly_returns(dates, navs)
    heatmap = _svg_monthly_heatmap(monthly, title="Monthly returns")

    window = min(metrics_cfg.trading_days_per_year, max(2, len(returns)))
    roll = (
        _rolling_sharpe(returns, window, metrics_cfg.trading_days_per_year)
        if len(returns) >= 2
        else []
    )
    sharpe_chart = _svg_line_chart(
        title=f"Rolling {window}-day Sharpe (net, annualised)", y_label="Sharpe",
        series=[("rolling Sharpe", list(roll))],
    )

    if not bundle.equity_curve.is_empty() and "positions_value" in bundle.equity_curve.columns:
        exposure = [
            (pv / nav) if nav else None
            for pv, nav in zip(
                bundle.equity_curve["positions_value"].cast(pl.Float64, strict=False).to_list(),
                navs, strict=True,
            )
        ]
    else:
        exposure = []
    exposure_chart = _svg_line_chart(
        title="Gross exposure over time", y_label="Positions value / NAV",
        series=[("exposure", list(exposure))],
    )

    cum_cost, cum_gross = _cumulative_cost_vs_gross(dates, navs, bundle.blotter)
    cost_chart = _svg_line_chart(
        title="Cumulative cost vs. cumulative gross return", y_label="Fraction of starting NAV",
        series=[("cumulative cost", list(cum_cost)), ("cumulative gross return", list(cum_gross))],
    )

    return _Charts(
        equity=equity_chart, drawdown=dd_chart, monthly_heatmap=heatmap,
        rolling_sharpe=sharpe_chart, exposure=exposure_chart, cost_vs_gross=cost_chart,
    )


# ---------------------------------------------------------------------------
# Markdown renderer
# ---------------------------------------------------------------------------


def _verdict_box_md(verdict: dict[str, Any] | None) -> list[str]:
    if verdict is None:
        return ["## 2. Verdict", "", "**not yet gated** — run `mqf validate gauntlet` against "
                "this exact spec/config/data snapshot to get a PASS/FAIL verdict.", ""]
    lines = [f"## 2. Verdict: {verdict.get('verdict', 'UNKNOWN')}", ""]
    checks = verdict.get("checks", [])
    failing = [c for c in checks if c.get("severity") == "required" and not c.get("passed")]
    if failing:
        lines.append("Failing checks:")
        lines.append("")
        for c in failing:
            lines.append(f"- **{c.get('check_id')}**: {c.get('explanation')}")
        lines.append("")
    lines.append("| check | severity | passed | value | threshold |")
    lines.append("|---|---|---|---|---|")
    for c in checks:
        lines.append(
            f"| {c.get('check_id')} | {c.get('severity')} | {c.get('passed')} | "
            f"{c.get('value')} | {c.get('threshold')} |"
        )
    lines.append("")
    return lines


def _metrics_table_md(perf: PerformanceMetrics) -> list[str]:
    rows = [
        ("Total return", _fmt_pct(perf.total_return)),
        ("CAGR", _fmt_pct(perf.cagr)),
        ("Sharpe (net, annualised)", _fmt_num(perf.sharpe_ratio)),
        ("Sortino", _fmt_num(perf.sortino_ratio)),
        ("Max drawdown", _fmt_pct(perf.max_drawdown)),
        ("Max drawdown duration (days)", str(perf.max_drawdown_duration_days)),
        ("Calmar", _fmt_num(perf.calmar_ratio)),
        ("Volatility (annualised)", _fmt_pct(perf.volatility_ann)),
        ("Beta to benchmark", _fmt_num(perf.beta_to_set)),
        ("Alpha vs. benchmark", _fmt_pct(perf.alpha_vs_set)),
    ]
    lines = ["| metric | value |", "|---|---|"]
    lines += [f"| {k} | {v} |" for k, v in rows]
    return lines


def _cost_section_md(perf: PerformanceMetrics) -> list[str]:
    c = perf.costs
    rows = [
        ("Total costs (THB)", _fmt_num(c.total_costs_thb, digits=2)),
        ("Total costs (bps of avg NAV)", _fmt_num(c.total_costs_bps_of_avg_nav, digits=1)),
        ("Cost as fraction of gross return", _fmt_pct(c.cost_fraction_of_gross_return)),
        ("Cost drag on CAGR", _fmt_pct(c.cost_drag_on_cagr)),
        ("Trades hitting minimum commission", str(c.trades_hitting_min_commission)),
    ]
    lines = ["| metric | value |", "|---|---|"]
    lines += [f"| {k} | {v} |" for k, v in rows]
    return lines


def _trade_stats_md(perf: PerformanceMetrics) -> list[str]:
    lines = [
        f"- Number of trades: {perf.num_trades}",
        f"- Trades per year: {_fmt_num(perf.trades_per_year, digits=1)}",
        f"- Turnover (annualised): {_fmt_num(perf.turnover_ann, digits=2)}",
        "- Hit rate, avg win/loss, and holding period: **not tracked** — the engine's blotter "
        "does not record per-trade realised P&L or holding days yet (see module docstring, "
        "simplification 2).",
    ]
    return lines


def _monthly_table_md(monthly: dict[tuple[int, int], float]) -> list[str]:
    if not monthly:
        return ["_no monthly returns available._"]
    years = sorted({y for y, _m in monthly})
    header = ["| year | " + " | ".join(f"{m:02d}" for m in range(1, 13)) + " |"]
    sep = ["|---" * 13 + "|"]
    rows = []
    for y in years:
        cells = []
        for m in range(1, 13):
            v = monthly.get((y, m))
            cells.append(f"{v * 100:.1f}%" if v is not None else "")
        rows.append(f"| {y} | " + " | ".join(cells) + " |")
    return header + sep + rows


def _assumptions_md(bundle: RunBundle) -> list[str]:
    assumptions = bundle.assumptions_json
    lines = ["| assumption | configured value |", "|---|---|"]
    for key in REQUIRED_ASSUMPTION_KEYS:
        value = assumptions.get(key, "**missing from this run's artifacts**")
        lines.append(f"| {key} | {value} |")
    extra = sorted(set(assumptions) - set(REQUIRED_ASSUMPTION_KEYS))
    for key in extra:
        lines.append(f"| {key} | {assumptions[key]} |")
    return lines


def _render_markdown(
    bundle: RunBundle,
    perf: PerformanceMetrics,
    verdict: dict[str, Any] | None,
    monthly: dict[tuple[int, int], float],
) -> str:
    lines: list[str] = []
    spec = bundle.spec_fields
    lines += [
        f"# Tearsheet: {spec.get('id', 'unknown strategy')} v{spec.get('version', '?')}",
        "",
        "## 1. Header",
        "",
        f"- strategy id: `{spec.get('id', 'unknown')}`",
        f"- version: {spec.get('version', 'unknown')}",
        f"- run_id: `{bundle.run_id}`",
        f"- spec_hash: `{bundle.spec_hash or 'unavailable'}`",
        f"- config_hash: `{bundle.config_hash or 'unavailable'}`",
        f"- data_snapshot_hash: `{bundle.data_snapshot_hash or 'unavailable'}`",
        f"- gate verdict: {verdict.get('verdict') if verdict else 'not yet gated'}",
        "",
        "### Hypothesis (verbatim)",
        "",
        f"> {bundle.hypothesis or '_no hypothesis on record for this run_'}",
        "",
    ]
    lines += _verdict_box_md(verdict)
    lines += [
        "## 3. Out-of-sample performance",
        "",
        "This is the evidence: the equity curve this run actually produced, first and largest "
        "in this report by design.",
    ]
    if verdict is None:
        lines.append(
            "_This run has not been matched to a gate verdict — its window is not confirmed "
            "out-of-sample. Treat the numbers below as exploratory, not as evidence of edge._"
        )
    lines += ["", *_metrics_table_md(perf), ""]
    lines += ["## 4. Cost reality", "", *_cost_section_md(perf), ""]
    lines += [
        "## 5. Risk", "",
        f"- Max drawdown: {_fmt_pct(perf.max_drawdown)} over "
        f"{perf.max_drawdown_duration_days} days",
        f"- Volatility (annualised): {_fmt_pct(perf.volatility_ann)}",
        "- Position concentration and sector exposure: **not tracked** — see module docstring, "
        "simplification 3.",
        "",
    ]
    lines += ["## 6. Trade stats", "", *_trade_stats_md(perf), ""]
    lines += ["## 7. Regime split", ""]
    if verdict is not None:
        regime_check = next(
            (c for c in verdict.get("checks", []) if c.get("check_id") == "GATE_REGIME"), None
        )
        if regime_check is not None:
            lines.append(f"- {regime_check.get('explanation')}")
        else:
            lines.append("_gate verdict on record has no regime check._")
    else:
        lines.append(
            "_not available — this run was not gated; regime segmentation is part of "
            "`mqf validate gauntlet`, not a single backtest run._"
        )
    lines.append("")
    lines += ["## 8. Robustness", ""]
    if verdict is not None:
        robustness_ids = (
            "GATE_PARAM_ROBUST", "GATE_BASELINE_RANDOM", "GATE_BASELINE_SHUFFLE",
            "GATE_BASELINE_BUYHOLD", "GATE_SURVIVORSHIP", "GATE_DSR", "GATE_PBO",
            "GATE_TRACK_LENGTH",
        )
        checks_by_id = {c.get("check_id"): c for c in verdict.get("checks", [])}
        for cid in robustness_ids:
            c = checks_by_id.get(cid)
            if c is not None:
                lines.append(f"- **{cid}**: {c.get('explanation')}")
    else:
        lines.append(
            "_not available — this run was not gated; parameter robustness, randomisation "
            "baselines, and survivorship delta are part of `mqf validate gauntlet`._"
        )
    lines.append("")
    lines += ["## 9. In-sample", "", "**Not evidence.**", "",
               "A single backtest run has no separate in-sample leg to present here — the "
               "in-sample/out-of-sample split is a property of the validation gauntlet's "
               "walk-forward analysis (`mqf validate gauntlet`), not of one run. This section "
               "is intentionally left without numbers rather than repeating section 3's figures "
               "under a misleading label.", ""]
    lines += ["## 10. Assumptions", "", *_assumptions_md(bundle), ""]
    lines += [
        "## 11. Appendix", "", "### Monthly returns (net, %)", "", *_monthly_table_md(monthly), "",
    ]
    env = bundle.environment_json
    lines += [
        "### Environment", "",
        f"- python: {env.get('python', 'unknown')}",
        f"- platform: {env.get('platform', 'unknown')}",
        f"- polars: {env.get('polars', 'unknown')}",
        "",
        "### Blotter sample (first 20 fills)", "",
    ]
    blotter = bundle.blotter
    if blotter.is_empty():
        lines.append("_no fills recorded._")
    else:
        wanted = ("date", "symbol", "side", "qty", "fill_price", "cost_thb")
        cols = [c for c in wanted if c in blotter.columns]
        sample = blotter.select(cols).head(20)
        lines.append("| " + " | ".join(cols) + " |")
        lines.append("|" + "---|" * len(cols))
        for row in sample.iter_rows(named=True):
            lines.append("| " + " | ".join(str(row[c]) for c in cols) + " |")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# HTML renderer
# ---------------------------------------------------------------------------


def _esc(x: Any) -> str:
    return _html.escape(str(x))


def _render_html(
    bundle: RunBundle,
    perf: PerformanceMetrics,
    verdict: dict[str, Any] | None,
    monthly: dict[tuple[int, int], float],
    charts: _Charts,
) -> str:
    spec = bundle.spec_fields
    verdict_label = _esc(verdict.get("verdict")) if verdict else "not yet gated"
    verdict_class = "pass" if verdict and verdict.get("verdict") == "PASS" else (
        "fail" if verdict and verdict.get("verdict") == "FAIL" else "pending"
    )

    def metrics_rows() -> str:
        rows = [
            ("Total return", _fmt_pct(perf.total_return)),
            ("CAGR", _fmt_pct(perf.cagr)),
            ("Sharpe (net, annualised)", _fmt_num(perf.sharpe_ratio)),
            ("Sortino", _fmt_num(perf.sortino_ratio)),
            ("Max drawdown", _fmt_pct(perf.max_drawdown)),
            ("Calmar", _fmt_num(perf.calmar_ratio)),
            ("Volatility (annualised)", _fmt_pct(perf.volatility_ann)),
        ]
        return "".join(f"<tr><td>{_esc(k)}</td><td>{_esc(v)}</td></tr>" for k, v in rows)

    def checks_rows() -> str:
        if not verdict:
            return ""
        out = []
        for c in verdict.get("checks", []):
            out.append(
                f"<tr><td>{_esc(c.get('check_id'))}</td><td>{_esc(c.get('severity'))}</td>"
                f"<td>{_esc(c.get('passed'))}</td><td>{_esc(c.get('value'))}</td>"
                f"<td>{_esc(c.get('threshold'))}</td></tr>"
            )
        return "".join(out)

    def assumptions_rows() -> str:
        assumptions = bundle.assumptions_json
        out = []
        for key in REQUIRED_ASSUMPTION_KEYS:
            value = assumptions.get(key, "missing from this run's artifacts")
            out.append(f"<tr><td>{_esc(key)}</td><td>{_esc(value)}</td></tr>")
        return "".join(out)

    hypothesis = _esc(bundle.hypothesis or "no hypothesis on record for this run")

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>Tearsheet: {_esc(spec.get("id", "unknown"))} v{_esc(spec.get("version", "?"))}</title>
<style>
body {{ font-family: -apple-system, Segoe UI, Arial, sans-serif; margin: 2rem auto;
        max-width: 900px; color: #1f2328; }}
h1, h2 {{ border-bottom: 1px solid #d0d7de; padding-bottom: 4px; }}
table {{ border-collapse: collapse; width: 100%; margin: 0.5rem 0 1rem; }}
td, th {{ border: 1px solid #d0d7de; padding: 4px 8px; font-size: 13px; text-align: left; }}
.verdict {{ display: inline-block; padding: 4px 12px; border-radius: 4px; font-weight: 700; }}
.verdict.pass {{ background: #dafbe1; color: #116329; }}
.verdict.fail {{ background: #ffebe9; color: #82071e; }}
.verdict.pending {{ background: #fff8c5; color: #4d2d00; }}
.note {{ color: #57606a; font-size: 13px; }}
blockquote {{ border-left: 3px solid #d0d7de; margin: 0.5rem 0; padding: 0 1rem; color: #24292f; }}
</style></head>
<body>
<h1>Tearsheet: {_esc(spec.get("id", "unknown strategy"))} v{_esc(spec.get("version", "?"))}</h1>

<h2>1. Header</h2>
<ul>
<li>run_id: <code>{_esc(bundle.run_id)}</code></li>
<li>spec_hash: <code>{_esc(bundle.spec_hash or "unavailable")}</code></li>
<li>config_hash: <code>{_esc(bundle.config_hash or "unavailable")}</code></li>
<li>data_snapshot_hash: <code>{_esc(bundle.data_snapshot_hash or "unavailable")}</code></li>
</ul>
<p><strong>Hypothesis (verbatim):</strong></p>
<blockquote>{hypothesis}</blockquote>

<h2>2. Verdict</h2>
<p><span class="verdict {verdict_class}">{verdict_label}</span></p>
<table><tr><th>check</th><th>severity</th><th>passed</th><th>value</th><th>threshold</th></tr>
{checks_rows()}</table>

<h2>3. Out-of-sample performance</h2>
<p class="note">The equity curve this run actually produced — net, THB, first and largest in
this report by design.{"" if verdict else " This run has not been matched to a gate verdict; "
                          "treat these numbers as exploratory, not as evidence of edge."}</p>
{charts.equity}
{charts.drawdown}
<table><tr><th>metric</th><th>value</th></tr>{metrics_rows()}</table>

<h2>4. Cost reality</h2>
{charts.cost_vs_gross}
<table><tr><th>metric</th><th>value</th></tr>
<tr><td>Total costs (THB)</td><td>{_esc(_fmt_num(perf.costs.total_costs_thb, digits=2))}</td></tr>
<tr><td>Cost as fraction of gross return</td>
<td>{_esc(_fmt_pct(perf.costs.cost_fraction_of_gross_return))}</td></tr>
<tr><td>Cost drag on CAGR</td><td>{_esc(_fmt_pct(perf.costs.cost_drag_on_cagr))}</td></tr>
</table>

<h2>5. Risk</h2>
{charts.exposure}
<p class="note">Position concentration and sector exposure: not tracked (see module
docstring, simplification 3).</p>

<h2>6. Trade stats</h2>
<ul>
<li>Number of trades: {perf.num_trades}</li>
<li>Turnover (annualised): {_esc(_fmt_num(perf.turnover_ann, digits=2))}</li>
<li>Hit rate / avg win-loss / holding period: not tracked (see module docstring,
simplification 2).</li>
</ul>

<h2>7. Regime split</h2>
<p class="note">{_esc(_regime_note(verdict))}</p>

<h2>8. Robustness</h2>
<p class="note">{_esc(_robustness_note(verdict))}</p>
{charts.rolling_sharpe}

<h2>9. In-sample</h2>
<p><strong>Not evidence.</strong> A single backtest run has no separate in-sample leg — that
split is a property of the validation gauntlet's walk-forward analysis
(<code>mqf validate gauntlet</code>), not of one run.</p>

<h2>10. Assumptions</h2>
<table><tr><th>assumption</th><th>configured value</th></tr>{assumptions_rows()}</table>

<h2>11. Appendix</h2>
{charts.monthly_heatmap}
<p class="note">python: {_esc(bundle.environment_json.get("python", "unknown"))} ·
platform: {_esc(bundle.environment_json.get("platform", "unknown"))} ·
polars: {_esc(bundle.environment_json.get("polars", "unknown"))}</p>
</body></html>
"""


def _regime_note(verdict: dict[str, Any] | None) -> str:
    if verdict is None:
        return (
            "not available — this run was not gated; regime segmentation is part of "
            "`mqf validate gauntlet`."
        )
    check = next((c for c in verdict.get("checks", []) if c.get("check_id") == "GATE_REGIME"), None)
    return str(check.get("explanation")) if check else "gate verdict on record has no regime check."


def _robustness_note(verdict: dict[str, Any] | None) -> str:
    if verdict is None:
        return (
            "not available — this run was not gated; parameter robustness, randomisation "
            "baselines, and survivorship delta are part of `mqf validate gauntlet`."
        )
    return (
        "see the verdict checks table in section 2 for GATE_PARAM_ROBUST, "
        "GATE_BASELINE_*, and GATE_SURVIVORSHIP."
    )
