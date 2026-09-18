"""Tests for the CSV investor-flow adapter's remaining gaps (B4).

Wide-format parsing (`_is_wide_format`, `_normalise_columns`, `_wide_to_long`) is
already covered in test_flows.py; this file covers long-format parsing, the
CSV-discovery fallback, and `CSVFlowAdapter.fetch`'s missing-file path.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl
import pytest

from mqf.data.sources.csv_flow_adapter import (
    CSVFlowAdapter,
    _find_latest_csv,
    _normalise_columns,
    _normalise_long,
    _to_float,
)

# ── _to_float ─────────────────────────────────────────────────────────────────

def test_to_float_parses_comma_separated_number():
    assert _to_float("1,234.5") == pytest.approx(1234.5)


def test_to_float_returns_none_for_none():
    assert _to_float(None) is None


def test_to_float_returns_none_for_unparseable_string():
    assert _to_float("n/a") is None


# ── _find_latest_csv ────────────────────────────────────────────────────────

def test_find_latest_csv_returns_none_when_dir_missing(tmp_path: Path):
    assert _find_latest_csv(tmp_path / "nope") is None


def test_find_latest_csv_returns_none_when_dir_empty(tmp_path: Path):
    assert _find_latest_csv(tmp_path) is None


def test_find_latest_csv_returns_newest_by_name(tmp_path: Path):
    (tmp_path / "2024-01-01.csv").write_text("a\n1\n")
    (tmp_path / "2024-02-01.csv").write_text("a\n1\n")
    result = _find_latest_csv(tmp_path)
    assert result.name == "2024-02-01.csv"


# ── _normalise_long ───────────────────────────────────────────────────────────

def test_normalise_long_maps_investor_type_aliases():
    df = _normalise_columns(
        pl.DataFrame(
            {
                "date": ["2024-01-02"],
                "investor_type": ["local_institution"],
                "buy_value": [1_000_000.0],
                "sell_value": [800_000.0],
            }
        )
    )
    result = _normalise_long(df, "SET")
    assert result["investor_type"][0] == "INSTITUTION"


def test_normalise_long_computes_net_when_missing():
    df = _normalise_columns(
        pl.DataFrame(
            {
                "date": ["2024-01-02"],
                "investor_type": ["FOREIGN"],
                "buy": [1_000_000.0],
                "sell": [800_000.0],
            }
        )
    )
    result = _normalise_long(df, "SET")
    assert float(result["net_value_thb"][0]) == pytest.approx(200_000.0)


def test_normalise_long_defaults_market_and_source_label():
    df = _normalise_columns(
        pl.DataFrame(
            {
                "trade_date": ["2024-01-02"],
                "investor_type": ["FOREIGN"],
                "buy_value_thb": [1.0],
                "sell_value_thb": [1.0],
            }
        )
    )
    result = _normalise_long(df, "MAI")
    assert result["market"][0] == "MAI"
    assert result["source_label"][0] is None


# ── CSVFlowAdapter.fetch ──────────────────────────────────────────────────────

def test_fetch_missing_csv_returns_empty_payload(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # no data/raw/csv_import/investor_flow here
    adapter = CSVFlowAdapter()
    payload = adapter.fetch(date(2024, 1, 1), date(2024, 1, 31))
    assert payload.frame.height == 0
    assert payload.metadata["path"] is None


def test_fetch_long_format_filters_to_window(tmp_path: Path):
    csv_content = (
        "trade_date,investor_type,buy_value,sell_value\n"
        "2023-12-31,FOREIGN,1.0,1.0\n"
        "2024-01-15,FOREIGN,2.0,1.0\n"
    )
    csv_path = tmp_path / "flows.csv"
    csv_path.write_text(csv_content)

    adapter = CSVFlowAdapter()
    payload = adapter.fetch(date(2024, 1, 1), date(2024, 1, 31), csv_path=csv_path)

    assert payload.frame.height == 1
    assert payload.frame["trade_date"][0] == date(2024, 1, 15)
