"""Shared fixtures for CLI tests."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def isolated_config(tmp_path: Path) -> Path:
    """A copy of `config/` with every write path redirected under `tmp_path`.

    Any CLI command that loads config may open the store. Without this, tests
    hit the operator's real `data/mqf.duckdb` and fail intermittently on
    DuckDB's single-writer lock whenever another process holds it open.
    """
    config_dir = tmp_path / "config"
    shutil.copytree(_REPO_ROOT / "config", config_dir)
    base = config_dir / "base.yaml"
    text = base.read_text(encoding="utf-8")
    text = text.replace("store: data/mqf.duckdb", f"store: {tmp_path / 'store.duckdb'}")
    text = text.replace("runs: runs", f"runs: {(tmp_path / 'runs').as_posix()}")
    text = text.replace("output_dir: reports", f"output_dir: {(tmp_path / 'reports').as_posix()}")
    base.write_text(text, encoding="utf-8")
    return config_dir
