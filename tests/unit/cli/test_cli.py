"""CLI plumbing tests (A3): help surface, stub exit codes, JSON validity, dry-run."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from mqf.cli import app

runner = CliRunner()


def test_help_lists_all_command_groups() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for group in ["data", "universe", "features", "backtest", "validate", "strategy", "report"]:
        assert group in result.output


def test_each_group_help_lists_its_commands() -> None:
    result = runner.invoke(app, ["backtest", "--help"])
    assert result.exit_code == 0
    assert "run" in result.output
    assert "compare" in result.output


def test_strategy_list_on_empty_registry_exits_0(isolated_config: Path) -> None:
    """G4: `strategy list` is implemented -- an empty registry is not an error."""
    result = runner.invoke(app, ["--config", str(isolated_config), "strategy", "list"])
    assert result.exit_code == 0
    assert "status" in result.output


def test_unimplemented_backtest_run_names_task_e3(tmp_path: Path) -> None:
    spec = tmp_path / "spec.yaml"
    spec.write_text("id: test\n", encoding="utf-8")
    result = runner.invoke(app, ["backtest", "run", "--spec", str(spec)])
    assert result.exit_code == 2
    assert "E3" in result.output


def test_json_flag_produces_valid_json_on_handled_error(isolated_config: Path) -> None:
    """G4: `strategy status` is implemented -- an unknown id is a usage error, not a stub."""
    result = runner.invoke(
        app, ["--json", "--config", str(isolated_config), "strategy", "status", "--id", "x"]
    )
    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert payload["exit_code"] == 2
    assert "no registry entry" in payload["error"]


def test_bad_date_format_exits_2_not_traceback() -> None:
    result = runner.invoke(app, ["features", "compute", "--feature", "mom", "--date", "16-09-2026"])
    assert result.exit_code == 2
    assert "YYYY-MM-DD" in result.output
    assert "Traceback" not in result.output


def test_dry_run_data_refresh_writes_nothing(
    tmp_path: Path, isolated_config: Path, monkeypatch
) -> None:
    before = {p: p.stat().st_mtime for p in tmp_path.rglob("*") if p.is_file()}

    result = runner.invoke(app, ["--config", str(isolated_config), "data", "refresh", "--dry-run"])
    assert result.exit_code == 0
    assert "dry-run" in result.output

    after = {p: p.stat().st_mtime for p in tmp_path.rglob("*") if p.is_file()}
    assert before == after


def test_data_refresh_wires_all_five_ingest_sources(
    tmp_path: Path, isolated_config: Path, monkeypatch
) -> None:
    """B1-B5: `data refresh` calls every ingest function in order, not a stub."""
    from unittest.mock import MagicMock

    import mqf.data.ingest.calendar as calendar_mod
    import mqf.data.ingest.corporate_actions as corp_actions_mod
    import mqf.data.ingest.flows as flows_mod
    import mqf.data.ingest.prices as prices_mod
    import mqf.data.ingest.security_master as sm_mod
    from mqf.data.sources.base import IngestResult


    calls: list[str] = []

    def _tracking_mock(name: str, dataset: str) -> MagicMock:
        def _record(*_args: object, **_kwargs: object) -> IngestResult:
            calls.append(name)
            return IngestResult(
                run_id="r", source_id="fake", dataset=dataset, rows_written=1,
                symbols_fetched=["PTT"], symbols_empty=[], date_start=None, date_end=None,
            )

        return MagicMock(side_effect=_record)

    monkeypatch.setattr(
        sm_mod, "ingest_security_master", _tracking_mock("securities", "security_master")
    )
    monkeypatch.setattr(prices_mod, "ingest_prices", _tracking_mock("prices", "prices"))
    monkeypatch.setattr(
        corp_actions_mod,
        "ingest_corporate_actions",
        _tracking_mock("corp-actions", "corporate_actions"),
    )
    monkeypatch.setattr(flows_mod, "ingest_flows", _tracking_mock("flows", "investor_flow"))
    monkeypatch.setattr(calendar_mod, "ingest_calendar", _tracking_mock("calendar", "calendar"))

    result = runner.invoke(app, ["--config", str(isolated_config), "data", "refresh"])

    assert result.exit_code == 0, result.output
    assert calls == ["securities", "prices", "corp-actions", "flows", "calendar"]
    for name in ("securities", "prices", "corp-actions", "flows", "calendar"):
        assert name in result.output


def test_data_refresh_single_source_only_calls_that_ingest(
    tmp_path: Path, isolated_config: Path, monkeypatch
) -> None:
    from unittest.mock import MagicMock

    import mqf.data.ingest.prices as prices_mod
    import mqf.data.ingest.security_master as sm_mod
    from mqf.data.sources.base import IngestResult


    prices_mock = MagicMock(
        return_value=IngestResult(
            run_id="r", source_id="fake", dataset="prices", rows_written=5,
            symbols_fetched=["PTT"], symbols_empty=[], date_start=None, date_end=None,
        )
    )
    securities_mock = MagicMock()
    monkeypatch.setattr(prices_mod, "ingest_prices", prices_mock)
    monkeypatch.setattr(sm_mod, "ingest_security_master", securities_mock)

    result = runner.invoke(
        app, ["--config", str(isolated_config), "data", "refresh", "--source", "prices"]
    )

    assert result.exit_code == 0, result.output
    prices_mock.assert_called_once()
    securities_mock.assert_not_called()


def test_data_refresh_rejects_unknown_source(isolated_config: Path) -> None:
    result = runner.invoke(
        app, ["--config", str(isolated_config), "data", "refresh", "--source", "bogus"]
    )
    assert result.exit_code == 2
    assert "bogus" in result.output


def test_version_flag() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0


def test_report_tearsheet_writes_both_formats(tmp_path: Path, isolated_config: Path) -> None:
    """H2: `report tearsheet` is implemented — renders a real run to md + html."""
    from datetime import date

    from mqf.backtest.engine import run_backtest
    from mqf.backtest.types import DateWindow
    from mqf.strategy.spec import StrategySpec
    from tests.unit.validation.conftest import (
        BACKTEST_CFG,
        COST_CFG,
        EXEC_CFG,
        LEDGER_CFG,
        MARKET_CFG,
        RISK_CFG,
        TAX_CFG,
        SyntheticReader,
        make_synthetic_panel,
    )

    runs_dir = tmp_path / "runs"

    spec = StrategySpec.model_validate({
        "id": "cli_fixture",
        "hypothesis": "CLI smoke-test fixture strategy; ranks on 20-day traded value.",
        "version": 1,
        "universe": "test",
        "features": [{"name": "adv_20"}],
        "signal": {"expression": "adv_20", "filters": []},
        "entry": {"rank": "top_n", "n": 2},
        "exit": {"rules": [{"holding_days_gte": 5}]},
        "rebalance": {"frequency": "weekly", "day": "monday", "execution": "next_open"},
        "sizing": {"method": "equal_weight", "target_positions": 2},
        "params": {},
        "param_grid": {},
    })
    reader = SyntheticReader(make_synthetic_panel())
    artifact = run_backtest(
        spec=spec,
        window=DateWindow(start=date(2018, 4, 2), end=date(2018, 7, 2)),
        cfg=BACKTEST_CFG, execution_cfg=EXEC_CFG, cost_cfg=COST_CFG, market_cfg=MARKET_CFG,
        risk_cfg=RISK_CFG, sizing_cfg=RISK_CFG.sizing, ledger_cfg=LEDGER_CFG, tax_cfg=TAX_CFG,
        reader=reader, runs_dir=runs_dir, config_hash="cli_test_hash",
    )

    result = runner.invoke(
        app, ["--config", str(isolated_config), "report", "tearsheet", "--run", artifact.run_id]
    )
    assert result.exit_code == 0, result.output
    out_dir = tmp_path / "reports" / artifact.run_id
    assert (out_dir / "tearsheet.md").exists()
    assert (out_dir / "tearsheet.html").exists()


def test_report_tearsheet_unknown_run_is_usage_error(isolated_config: Path) -> None:
    result = runner.invoke(
        app, ["--config", str(isolated_config), "report", "tearsheet", "--run", "does_not_exist"]
    )
    assert result.exit_code == 2
    assert "not found" in result.output


def test_report_tearsheet_bad_format_is_usage_error(isolated_config: Path) -> None:
    result = runner.invoke(
        app,
        ["--config", str(isolated_config), "report", "tearsheet", "--run", "x", "--format", "pdf"],
    )
    assert result.exit_code == 2
    assert "--format" in result.output
