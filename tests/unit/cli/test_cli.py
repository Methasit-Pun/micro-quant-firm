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


def test_strategy_list_on_empty_registry_exits_0(tmp_path: Path) -> None:
    """G4: `strategy list` is implemented -- an empty registry is not an error."""
    import shutil

    real_config_dir = Path(__file__).resolve().parents[3] / "config"
    fake_config_dir = tmp_path / "config"
    shutil.copytree(real_config_dir, fake_config_dir)
    (fake_config_dir / "base.yaml").write_text(
        (fake_config_dir / "base.yaml").read_text(encoding="utf-8").replace(
            "store: data/mqf.duckdb", f"store: {tmp_path / 'store.duckdb'}"
        ),
        encoding="utf-8",
    )

    result = runner.invoke(app, ["--config", str(fake_config_dir), "strategy", "list"])
    assert result.exit_code == 0
    assert "status" in result.output


def test_unimplemented_backtest_run_names_task_e3(tmp_path: Path) -> None:
    spec = tmp_path / "spec.yaml"
    spec.write_text("id: test\n", encoding="utf-8")
    result = runner.invoke(app, ["backtest", "run", "--spec", str(spec)])
    assert result.exit_code == 2
    assert "E3" in result.output


def test_json_flag_produces_valid_json_on_handled_error() -> None:
    """G4: `strategy status` is implemented -- an unknown id is a usage error, not a stub."""
    result = runner.invoke(app, ["--json", "strategy", "status", "--id", "x"])
    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert payload["exit_code"] == 2
    assert "no registry entry" in payload["error"]


def test_bad_date_format_exits_2_not_traceback() -> None:
    result = runner.invoke(app, ["features", "compute", "--feature", "mom", "--date", "16-09-2026"])
    assert result.exit_code == 2
    assert "YYYY-MM-DD" in result.output
    assert "Traceback" not in result.output


def test_dry_run_data_refresh_writes_nothing(tmp_path: Path, monkeypatch) -> None:
    # Point --config at a throwaway config dir that mirrors the real one so
    # load_config succeeds without touching the repo's config/.
    import shutil

    real_config_dir = Path(__file__).resolve().parents[3] / "config"
    fake_config_dir = tmp_path / "config"
    shutil.copytree(real_config_dir, fake_config_dir)

    before = {p: p.stat().st_mtime for p in tmp_path.rglob("*") if p.is_file()}

    result = runner.invoke(app, ["--config", str(fake_config_dir), "data", "refresh", "--dry-run"])
    assert result.exit_code == 0
    assert "dry-run" in result.output

    after = {p: p.stat().st_mtime for p in tmp_path.rglob("*") if p.is_file()}
    assert before == after


def test_version_flag() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
