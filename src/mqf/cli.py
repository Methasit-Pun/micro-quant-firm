"""The `mqf` command-line interface.

This module defines the full v1 command surface (A3). Behaviour behind each
command is implemented by the task that owns it; until then a command exits
2 and names the task that will implement it (A3 requirement 5) — a stub must
never silently succeed.

Exit codes (A3 requirement 2):
    0 success
    1 unexpected error
    2 usage error (including "not implemented yet")
    3 validation or data-quality failure
"""

from __future__ import annotations

import json as json_module
import sys
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Any, NoReturn

import typer

from mqf import __version__
from mqf.config import AppConfig, load_config
from mqf.logging import configure_logging

app = typer.Typer(
    name="mqf",
    help="Micro Quant Firm — point-in-time research and backtest engine for SET/mai equities.",
    no_args_is_help=True,
    add_completion=False,
)

data_app = typer.Typer(
    help="Data intake, verification, and snapshot hashing.", no_args_is_help=True
)
universe_app = typer.Typer(help="Per-date tradable universe construction.", no_args_is_help=True)
features_app = typer.Typer(
    help="Feature computation and the leakage test harness.", no_args_is_help=True
)
backtest_app = typer.Typer(help="Run and compare backtests.", no_args_is_help=True)
validate_app = typer.Typer(help="The validation gauntlet.", no_args_is_help=True)
strategy_app = typer.Typer(help="Strategy registry and promotion.", no_args_is_help=True)
report_app = typer.Typer(help="Tearsheet and run reporting.", no_args_is_help=True)

app.add_typer(data_app, name="data")
app.add_typer(universe_app, name="universe")
app.add_typer(features_app, name="features")
app.add_typer(backtest_app, name="backtest")
app.add_typer(validate_app, name="validate")
app.add_typer(strategy_app, name="strategy")
app.add_typer(report_app, name="report")


class ExitCode:
    """Exit code constants — see module docstring."""

    OK = 0
    UNEXPECTED_ERROR = 1
    USAGE_ERROR = 2
    VALIDATION_FAILURE = 3


@dataclass
class GlobalState:
    """Options parsed from the top-level `mqf` invocation, shared by every command."""

    config_path: Path | None
    log_level: str
    json_mode: bool
    quiet: bool


def _default_state() -> GlobalState:
    return GlobalState(config_path=None, log_level="INFO", json_mode=False, quiet=False)


state = _default_state()


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    config: Annotated[
        Path | None, typer.Option("--config", help="Path to the config directory.")
    ] = None,
    log_level: Annotated[
        str, typer.Option("--log-level", help="debug|info|warning|error")
    ] = "info",
    json_output: Annotated[
        bool, typer.Option("--json", help="Emit machine-readable JSON output.")
    ] = False,
    quiet: Annotated[bool, typer.Option("--quiet", help="Suppress non-essential output.")] = False,
    version: Annotated[
        bool, typer.Option("--version", help="Print the mqf version and exit.")
    ] = False,
) -> None:
    """Global options, applied to every subcommand."""
    if version:
        typer.echo(__version__)
        raise typer.Exit(ExitCode.OK)

    global state
    state = GlobalState(config_path=config, log_level=log_level, json_mode=json_output, quiet=quiet)
    configure_logging(log_level=log_level)
    ctx.obj = state

    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
        raise typer.Exit(ExitCode.OK)


def _parse_date(value: str, option_name: str) -> date:
    """Parse `YYYY-MM-DD` strictly; anything else is a usage error (A3 requirement 8)."""
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        _usage_error(f"{option_name} must be in YYYY-MM-DD format, got {value!r}")


def _usage_error(message: str) -> NoReturn:
    _emit_error(message, code=ExitCode.USAGE_ERROR)


def _emit_error(message: str, *, code: int) -> NoReturn:
    if state.json_mode:
        typer.echo(json_module.dumps({"error": message, "exit_code": code}))
    else:
        typer.echo(f"error: {message}", err=True)
    raise typer.Exit(code)


def _load_app_config() -> AppConfig:
    try:
        return load_config(path=state.config_path)
    except Exception as exc:  # config errors are usage errors, not crashes
        _usage_error(f"failed to load config: {exc}")


def _emit_hashes(cfg: AppConfig, *, data_snapshot_hash: str | None = None) -> None:
    """Print config_hash (and data_snapshot_hash, if a store read occurred) — A3 requirement 3."""
    payload: dict[str, Any] = {"config_hash": cfg.config_hash()}
    if data_snapshot_hash is not None:
        payload["data_snapshot_hash"] = data_snapshot_hash
    if not state.json_mode:
        for key, value in payload.items():
            typer.echo(f"{key}={value}", err=True)


def _not_implemented(task_id: str, command: str) -> NoReturn:
    _emit_error(
        f"'{command}' is not implemented in this version — see task {task_id}",
        code=ExitCode.USAGE_ERROR,
    )


# ---------------------------------------------------------------------------
# mqf data
# ---------------------------------------------------------------------------


_DATA_SOURCE_CHOICES = ("all", "prices", "securities", "corp-actions", "flows", "calendar")


@data_app.command("refresh")
def data_refresh(
    source: Annotated[
        str, typer.Option("--source", help="all|prices|securities|corp-actions|flows|calendar")
    ] = "all",
    since: Annotated[str | None, typer.Option("--since", help="YYYY-MM-DD")] = None,
    full: Annotated[
        bool, typer.Option("--full", help="Backfill from history_start, ignoring store state.")
    ] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Print what would be written; write nothing.")
    ] = False,
) -> None:
    """Ingest data (B1-B5) into the point-in-time store."""
    cfg = _load_app_config()
    _emit_hashes(cfg)
    since_date = _parse_date(since, "--since") if since is not None else None
    if source not in _DATA_SOURCE_CHOICES:
        _usage_error(f"--source must be one of {list(_DATA_SOURCE_CHOICES)}, got {source!r}")
    if dry_run:
        typer.echo("dry-run: would refresh source(s) " + source)
        raise typer.Exit(ExitCode.OK)

    from mqf.data.ingest.calendar import ingest_calendar
    from mqf.data.ingest.corporate_actions import ingest_corporate_actions
    from mqf.data.ingest.flows import ingest_flows
    from mqf.data.ingest.prices import ingest_prices
    from mqf.data.ingest.security_master import ingest_security_master
    from mqf.data.sources.base import IngestResult
    from mqf.data.store.schema import create_store, get_connection

    create_store(cfg.paths.store)

    # Securities before prices (prices resolves its symbol list from
    # dim_security when none is passed explicitly); calendar last so it can
    # derive trading days from whatever prices this run just wrote.
    steps: list[tuple[str, str]] = [
        ("securities", "securities"),
        ("prices", "prices"),
        ("corp-actions", "corp-actions"),
        ("flows", "flows"),
        ("calendar", "calendar"),
    ]

    results: dict[str, IngestResult] = {}
    try:
        with get_connection(cfg.paths.store, read_only=False) as conn:
            for key, label in steps:
                if source not in ("all", key):
                    continue
                if label == "securities":
                    results[label] = ingest_security_master(cfg, conn)
                elif label == "prices":
                    results[label] = ingest_prices(cfg, conn, since=since_date, full=full)
                elif label == "corp-actions":
                    results[label] = ingest_corporate_actions(
                        cfg, conn, since=since_date, full=full
                    )
                elif label == "flows":
                    results[label] = ingest_flows(cfg, conn, since=since_date, full=full)
                elif label == "calendar":
                    results[label] = ingest_calendar(cfg, conn)
    except Exception as exc:
        _emit_error(f"data refresh failed: {exc}", code=ExitCode.UNEXPECTED_ERROR)

    if state.json_mode:
        typer.echo(
            json_module.dumps(
                {
                    name: {
                        "source_id": r.source_id,
                        "rows_written": r.rows_written,
                        "symbols_fetched": len(r.symbols_fetched),
                        "symbols_empty": len(r.symbols_empty),
                    }
                    for name, r in results.items()
                }
            )
        )
    else:
        for name, r in results.items():
            typer.echo(
                f"{name}: {r.rows_written} rows written "
                f"(source={r.source_id}, symbols_fetched={len(r.symbols_fetched)}, "
                f"symbols_empty={len(r.symbols_empty)})"
            )
    raise typer.Exit(ExitCode.OK)


@data_app.command("verify")
def data_verify(
    report: Annotated[
        Path | None, typer.Option("--report", help="Path to write the report to.")
    ] = None,
    fail_on_severity: Annotated[
        str, typer.Option("--fail-on-severity", help="error|warning")
    ] = "error",
) -> None:
    """Run the data quality and reconciliation suite."""
    cfg = _load_app_config()
    from mqf.data.quality.runner import run_quality_suite

    result = run_quality_suite(cfg, report_dir=report)
    _emit_hashes(cfg)
    if state.json_mode:
        typer.echo(json_module.dumps(result.to_json_dict()))
    else:
        typer.echo(result.summary_text())
    if result.has_unwaived_at_or_above(fail_on_severity):
        raise typer.Exit(ExitCode.VALIDATION_FAILURE)
    raise typer.Exit(ExitCode.OK)


@data_app.command("snapshot-hash")
def data_snapshot_hash() -> None:
    """Print the current store's content hash."""
    cfg = _load_app_config()
    from mqf.data.store.schema import get_connection
    from mqf.data.store.snapshot import compute_snapshot_hash

    with get_connection(cfg.paths.store, read_only=True) as conn:
        info = compute_snapshot_hash(conn)
    _emit_hashes(cfg, data_snapshot_hash=info.snapshot_hash)
    if state.json_mode:
        typer.echo(json_module.dumps({"snapshot_hash": info.snapshot_hash}))
    else:
        typer.echo(info.snapshot_hash)


# ---------------------------------------------------------------------------
# mqf universe
# ---------------------------------------------------------------------------


@universe_app.command("show")
def universe_show(
    date_str: Annotated[str, typer.Option("--date", help="YYYY-MM-DD")],
    config_name: Annotated[str, typer.Option("--config-name")] = "liquid_set",
    show_rejected: Annotated[bool, typer.Option("--show-rejected")] = False,
) -> None:
    """Print the tradeable universe for a trade date, per a named preset."""
    trade_date = _parse_date(date_str, "--date")
    cfg = _load_app_config()
    if config_name not in cfg.universes:
        _usage_error(f"unknown universe preset {config_name!r}; known: {sorted(cfg.universes)}")

    from mqf.data.store.reader import DuckDBAsOfReader
    from mqf.universe.builder import UniverseConfig, build_universe

    preset = cfg.universes[config_name]
    ucfg = UniverseConfig(
        min_adv_thb=preset.min_adv_thb,
        adv_window=preset.adv_window,
        min_price_thb=preset.min_price_thb,
        max_price_thb=preset.max_price_thb,
        boards=preset.boards,
        index_member=preset.index_member,
        min_listing_days=preset.min_listing_days,
        exclude_halted=preset.exclude_halted,
        max_symbols=preset.max_symbols,
    )
    reader = DuckDBAsOfReader(cfg.paths.store, read_only=True)
    result = build_universe(reader, ucfg, trade_date)
    _emit_hashes(cfg, data_snapshot_hash=reader.snapshot_hash())

    if state.json_mode:
        payload = {
            "trade_date": result.trade_date.isoformat(),
            "symbols": list(result.symbols),
            "rejections": dict(result.rejections) if show_rejected else {},
        }
        typer.echo(json_module.dumps(payload))
        return

    typer.echo(f"universe[{config_name}] @ {trade_date}: {len(result.symbols)} symbols")
    for sym in result.symbols:
        typer.echo(f"  {sym}")
    if show_rejected:
        typer.echo(f"rejected: {len(result.rejections)}")
        for sym, reason in sorted(result.rejections.items()):
            typer.echo(f"  {sym}: {reason}")


# ---------------------------------------------------------------------------
# mqf features
# ---------------------------------------------------------------------------


@features_app.command("compute")
def features_compute(
    feature: Annotated[str, typer.Option("--feature")],
    date_str: Annotated[str, typer.Option("--date")],
    symbols: Annotated[str | None, typer.Option("--symbols", help="Comma-separated.")] = None,
) -> None:
    """Compute one feature for one date."""
    _parse_date(date_str, "--date")
    _load_app_config()
    _not_implemented("D1-D3", "features compute")


@features_app.command("list")
def features_list() -> None:
    """List every registered feature with its name, lookback, and dependencies."""
    _load_app_config()
    import mqf.features  # noqa: F401 — triggers @register decorators
    from mqf.features.registry import all_features

    registry = all_features()
    if state.json_mode:
        payload = []
        for name, cls in sorted(registry.items()):
            inst = cls()
            payload.append(
                {
                    "name": name,
                    "lookback_days": inst.lookback_days,
                    "dependencies": list(inst.dependencies),
                    "market_feature": inst.market_feature,
                }
            )
        typer.echo(json_module.dumps(payload))
    else:
        typer.echo(f"{'Name':<30} {'Lookback':>10} {'Market':>8}  Dependencies")
        typer.echo("-" * 70)
        for name, cls in sorted(registry.items()):
            inst = cls()
            deps = ", ".join(inst.dependencies) if inst.dependencies else "—"
            typer.echo(f"{name:<30} {inst.lookback_days:>10} {str(inst.market_feature):>8}  {deps}")
        typer.echo(f"\n{len(registry)} features registered.")
    raise typer.Exit(ExitCode.OK)


@features_app.command("leakage-test")
def features_leakage_test(
    feature: Annotated[str | None, typer.Option("--feature")] = None,
) -> None:
    """Shift a feature's inputs forward and assert the output only changes from that date."""
    _load_app_config()
    _not_implemented("D1", "features leakage-test")


# ---------------------------------------------------------------------------
# mqf backtest
# ---------------------------------------------------------------------------


@backtest_app.command("run")
def backtest_run(
    spec: Annotated[Path, typer.Option("--spec")],
    start: Annotated[str | None, typer.Option("--start")] = None,
    end: Annotated[str | None, typer.Option("--end")] = None,
    tag: Annotated[str | None, typer.Option("--tag")] = None,
) -> None:
    """Run a backtest from a StrategySpec."""
    if start is not None:
        _parse_date(start, "--start")
    if end is not None:
        _parse_date(end, "--end")
    _load_app_config()
    _not_implemented("E3", "backtest run")


@backtest_app.command("compare")
def backtest_compare(
    runs: Annotated[list[str], typer.Option("--runs")],
    format: Annotated[str, typer.Option("--format", help="terminal|markdown|json")] = "terminal",
    threshold: Annotated[
        float, typer.Option("--threshold", help="Relative metric change threshold (default 0.10).")
    ] = 0.10,
) -> None:
    """Diff two (or more) run artifacts by spec, config, data snapshot, and metrics."""
    if len(runs) < 2:
        _usage_error("--runs requires at least two run IDs")
    _load_app_config()

    from mqf.reporting.compare import (
        RunSummary,
        compare_many,
        compare_runs,
        render_json,
        render_markdown,
        render_terminal,
    )

    # Load run summaries from the runs/ directory
    cfg = _load_app_config()
    run_summaries: list[RunSummary] = []
    for run_id in runs:
        run_dir = cfg.paths.runs / run_id
        metrics_path = run_dir / "metrics.json"
        manifest_path = run_dir / "manifest.json"
        if not run_dir.exists():
            _usage_error(f"Run directory not found: {run_dir}")
        summary = RunSummary(
            run_id=run_id,
            spec_hash="",
            config_hash="",
            data_snapshot_hash="",
            metrics={},
        )
        if manifest_path.exists():
            manifest = json_module.loads(manifest_path.read_text(encoding="utf-8"))
            summary = RunSummary(
                run_id=run_id,
                spec_hash=manifest.get("spec_hash", ""),
                config_hash=manifest.get("config_hash", ""),
                data_snapshot_hash=manifest.get("data_snapshot_hash", ""),
                metrics={},
                spec_fields=manifest.get("spec_fields", {}),
                config_fields=manifest.get("config_fields", {}),
                data_table_stats=manifest.get("data_table_stats", {}),
            )
        if metrics_path.exists():
            summary.metrics.update(json_module.loads(metrics_path.read_text(encoding="utf-8")))
        run_summaries.append(summary)

    if len(run_summaries) == 2:
        diffs = [compare_runs(run_summaries[0], run_summaries[1], threshold)]
    else:
        diffs = compare_many(run_summaries, threshold)

    for diff in diffs:
        if format == "json":
            typer.echo(render_json(diff))
        elif format == "markdown":
            typer.echo(render_markdown(diff))
        else:
            typer.echo(render_terminal(diff))

    raise typer.Exit(ExitCode.OK)


# ---------------------------------------------------------------------------
# mqf validate
# ---------------------------------------------------------------------------


@validate_app.command("gauntlet")
def validate_gauntlet(
    spec: Annotated[Path, typer.Option("--spec")],
    start: Annotated[str | None, typer.Option("--start", help="YYYY-MM-DD")] = None,
    end: Annotated[str | None, typer.Option("--end", help="YYYY-MM-DD")] = None,
    use_holdout: Annotated[bool, typer.Option("--use-holdout")] = False,
    holdout_reason: Annotated[
        str | None, typer.Option("--holdout-reason", help="Required with --use-holdout.")
    ] = None,
) -> None:
    """Run the validation gauntlet against a StrategySpec."""
    cfg = _load_app_config()
    import mqf.features  # noqa: F401 - populate the feature registry
    from mqf.backtest.types import DateWindow
    from mqf.data.store.reader import DuckDBAsOfReader
    from mqf.strategy.loader import SpecLoadError, load_spec
    from mqf.strategy.spec import validate_spec_against_registry
    from mqf.validation import build_gauntlet_config, run_gauntlet

    try:
        loaded_spec = load_spec(spec)
    except SpecLoadError as exc:
        _emit_error(str(exc), code=ExitCode.VALIDATION_FAILURE)
    try:
        validate_spec_against_registry(loaded_spec)
    except ValueError as exc:
        _emit_error(str(exc), code=ExitCode.VALIDATION_FAILURE)

    if use_holdout and not holdout_reason:
        _usage_error("--use-holdout requires --holdout-reason (recorded in the journal)")

    start_date = _parse_date(start, "--start") if start else cfg.ingest.history_start
    end_date = _parse_date(end, "--end") if end else date.today()
    window = DateWindow(start=start_date, end=end_date)

    reader = DuckDBAsOfReader(cfg.paths.store, read_only=True)
    gauntlet_cfg = build_gauntlet_config(cfg, window)

    try:
        verdict = run_gauntlet(
            loaded_spec, gauntlet_cfg, reader,
            use_holdout=use_holdout, holdout_reason=holdout_reason or "",
        )
    except ValueError as exc:
        _emit_error(str(exc), code=ExitCode.USAGE_ERROR)

    _emit_hashes(cfg, data_snapshot_hash=verdict.data_snapshot_hash)
    if state.json_mode:
        typer.echo(json_module.dumps(verdict.to_json_dict()))
    else:
        typer.echo(f"verdict: {verdict.verdict}")
        typer.echo(f"trials_used[{verdict.theme}]: {verdict.trials_used}")
        typer.echo(f"report: {verdict.report_path}")
        if verdict.verdict == "FAIL":
            for c in verdict.failing_checks():
                typer.echo(f"  FAIL {c.check_id}: {c.explanation}")
    raise typer.Exit(ExitCode.OK if verdict.verdict == "PASS" else ExitCode.VALIDATION_FAILURE)


# ---------------------------------------------------------------------------
# mqf strategy
# ---------------------------------------------------------------------------


@strategy_app.command("validate")
def strategy_validate(
    spec: Annotated[Path, typer.Option("--spec")],
) -> None:
    """Validate a StrategySpec file without running a backtest."""
    _load_app_config()
    import mqf.features  # noqa: F401 — populate registry
    from mqf.strategy.loader import SpecLoadError, load_spec
    from mqf.strategy.spec import validate_spec_against_registry

    try:
        loaded_spec = load_spec(spec)
    except SpecLoadError as exc:
        _emit_error(str(exc), code=ExitCode.VALIDATION_FAILURE)

    try:
        validate_spec_against_registry(loaded_spec)
    except ValueError as exc:
        _emit_error(str(exc), code=ExitCode.VALIDATION_FAILURE)

    if state.json_mode:
        typer.echo(
            json_module.dumps(
                {"id": loaded_spec.id, "spec_hash": loaded_spec.spec_hash(), "valid": True}
            )
        )
    else:
        typer.echo(f"spec {loaded_spec.id!r} v{loaded_spec.version} is valid.")
        typer.echo(f"spec_hash={loaded_spec.spec_hash()}")
    raise typer.Exit(ExitCode.OK)


@strategy_app.command("list")
def strategy_list() -> None:
    """List every strategy in the registry with status, last verdict, trials, and verdict age."""
    cfg = _load_app_config()
    from mqf.validation import StrategyRegistry

    registry = StrategyRegistry(cfg.paths.store)
    entries = registry.list_all()

    if state.json_mode:
        typer.echo(
            json_module.dumps([
                {
                    "strategy_id": e.strategy_id, "strategy_version": e.strategy_version,
                    "status": e.status, "last_verdict": e.last_verdict,
                    "trials_used": e.trials_used, "verdict_age_days": e.verdict_age_days,
                }
                for e in entries
            ])
        )
        return
    typer.echo(f"{'id':<24} {'v':>3} {'status':<10} {'verdict':<6} {'trials':>7} {'age(d)':>8}")
    for e in entries:
        age = f"{e.verdict_age_days:.1f}" if e.verdict_age_days is not None else "-"
        typer.echo(
            f"{e.strategy_id:<24} {e.strategy_version:>3} {e.status:<10} "
            f"{e.last_verdict or '-':<6} {e.trials_used:>7} {age:>8}"
        )
    raise typer.Exit(ExitCode.OK)


@strategy_app.command("status")
def strategy_status(
    id: Annotated[str, typer.Option("--id")],
    version: Annotated[int | None, typer.Option("--version")] = None,
) -> None:
    """Show a strategy's registry status (latest version, or --version)."""
    cfg = _load_app_config()
    from mqf.validation import StrategyRegistry

    registry = StrategyRegistry(cfg.paths.store)
    entries = [e for e in registry.list_all() if e.strategy_id == id]
    if version is not None:
        entries = [e for e in entries if e.strategy_version == version]
    if not entries:
        suffix = f" v{version}" if version else ""
        _usage_error(f"no registry entry for strategy_id={id!r}{suffix}")
    entry = max(entries, key=lambda e: e.strategy_version)

    if state.json_mode:
        typer.echo(
            json_module.dumps({
                "strategy_id": entry.strategy_id, "strategy_version": entry.strategy_version,
                "status": entry.status, "spec_hash": entry.spec_hash, "theme": entry.theme,
                "trials_used": entry.trials_used, "last_verdict": entry.last_verdict,
                "verdict_age_days": entry.verdict_age_days,
            })
        )
        return
    typer.echo(f"{entry.strategy_id} v{entry.strategy_version}: {entry.status}")
    typer.echo(f"  last_verdict={entry.last_verdict} trials_used={entry.trials_used}")
    typer.echo(f"  spec_hash={entry.spec_hash}")
    if entry.verdict_age_days is not None:
        typer.echo(f"  verdict_age_days={entry.verdict_age_days:.1f}")
    raise typer.Exit(ExitCode.OK)


@strategy_app.command("promote")
def strategy_promote(
    id: Annotated[str, typer.Option("--id")],
    version: Annotated[int, typer.Option("--version")],
    spec: Annotated[Path, typer.Option("--spec", help="Spec file to hash-check against the PASS.")],
) -> None:
    """Promote a strategy to paper — refuses unless the gate verdict is PASS for this exact spec."""
    cfg = _load_app_config()
    from mqf.strategy.loader import SpecLoadError, load_spec
    from mqf.validation import PromotionRefused, StrategyRegistry

    try:
        loaded_spec = load_spec(spec)
    except SpecLoadError as exc:
        _emit_error(str(exc), code=ExitCode.VALIDATION_FAILURE)

    registry = StrategyRegistry(cfg.paths.store)
    try:
        registry.promote(id, version, loaded_spec.spec_hash())
    except PromotionRefused as exc:
        _emit_error(str(exc), code=ExitCode.VALIDATION_FAILURE)

    if state.json_mode:
        payload = {"strategy_id": id, "strategy_version": version, "status": "PROMOTED"}
        typer.echo(json_module.dumps(payload))
    else:
        typer.echo(f"{id} v{version} promoted.")
    raise typer.Exit(ExitCode.OK)


# ---------------------------------------------------------------------------
# mqf report
# ---------------------------------------------------------------------------


@report_app.command("tearsheet")
def report_tearsheet(
    run: Annotated[str, typer.Option("--run")],
    format: Annotated[str, typer.Option("--format", help="md|html|both")] = "both",
) -> None:
    """Render a run's tearsheet to `reporting.output_dir`."""
    if format not in ("md", "html", "both"):
        _usage_error(f"--format must be md|html|both, got {format!r}")
    cfg = _load_app_config()

    from mqf.reporting.tearsheet import TearsheetError, render_tearsheet

    run_dir = cfg.paths.runs / run
    try:
        result = render_tearsheet(
            run_dir,
            reporting_cfg=cfg.reporting,
            app_metrics_cfg=cfg.metrics,
            store_path=cfg.paths.store,
        )
    except TearsheetError as exc:
        _usage_error(str(exc))

    out_dir = cfg.reporting.output_dir / result.run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    if format in ("md", "both"):
        md_path = out_dir / "tearsheet.md"
        md_path.write_text(result.markdown, encoding="utf-8")
        written.append(md_path)
    if format in ("html", "both"):
        html_path = out_dir / "tearsheet.html"
        html_path.write_text(result.html, encoding="utf-8")
        written.append(html_path)

    _emit_hashes(cfg)
    if state.json_mode:
        typer.echo(
            json_module.dumps({"run_id": result.run_id, "written": [str(p) for p in written]})
        )
    else:
        for p in written:
            typer.echo(f"wrote {p}")
    raise typer.Exit(ExitCode.OK)


def run() -> None:
    """Console-script entry point. Translates uncaught exceptions to exit code 1."""
    try:
        app()
    except typer.Exit:
        raise
    except Exception as exc:  # pragma: no cover - exercised via CliRunner in tests
        if state.log_level.lower() == "debug":
            raise
        typer.echo(f"error: {exc}", err=True)
        sys.exit(ExitCode.UNEXPECTED_ERROR)


if __name__ == "__main__":
    run()
