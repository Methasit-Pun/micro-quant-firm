"""Universe builder tests (C4 acceptance criteria)."""

from __future__ import annotations

import time
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from mqf.data.store.reader import DuckDBAsOfReader
from mqf.data.store.schema import get_connection
from mqf.universe.builder import UniverseConfig, build_universe, build_universe_panel

_DEFAULT_CFG = UniverseConfig(
    min_adv_thb=Decimal("5000000"),
    adv_window=20,
    min_price_thb=Decimal("1.0"),
    min_listing_days=250,
)


def test_delisted_name_appears_for_its_live_window(universe_store: Path) -> None:
    reader = DuckDBAsOfReader(universe_store, read_only=True)
    result = build_universe(reader, _DEFAULT_CFG, date(2018, 6, 1))
    assert "DEAD" in result.symbols


def test_delisted_name_absent_after_delisting(universe_store: Path) -> None:
    reader = DuckDBAsOfReader(universe_store, read_only=True)
    result = build_universe(reader, _DEFAULT_CFG, date(2019, 6, 1))
    assert "DEAD" not in result.symbols
    assert result.rejections["DEAD"] == "DELISTED"


def test_liquid_name_included(universe_store: Path) -> None:
    reader = DuckDBAsOfReader(universe_store, read_only=True)
    result = build_universe(reader, _DEFAULT_CFG, date(2024, 2, 10))
    assert "LIQUID" in result.symbols


def test_too_recent_listing_rejected(universe_store: Path) -> None:
    reader = DuckDBAsOfReader(universe_store, read_only=True)
    result = build_universe(reader, _DEFAULT_CFG, date(2024, 2, 10))
    assert result.rejections["NEW"] == "INSUFFICIENT_HISTORY"


def test_illiquid_name_rejected_low_adv(universe_store: Path) -> None:
    reader = DuckDBAsOfReader(universe_store, read_only=True)
    result = build_universe(reader, _DEFAULT_CFG, date(2024, 2, 10))
    assert result.rejections["ILLIQUID"] == "LOW_ADV"


def test_penny_stock_rejected_low_price(universe_store: Path) -> None:
    reader = DuckDBAsOfReader(universe_store, read_only=True)
    result = build_universe(reader, _DEFAULT_CFG, date(2024, 2, 10))
    assert result.rejections["PENNY"] == "LOW_PRICE"


def test_affordability_filter_excludes_expensive_stock(universe_store: Path) -> None:
    # 50,000 THB capital, 15% max weight -> one lot must cost under ~7,500 THB
    # (price < 75 THB at 100-share lots). EXPENSIVE trades at 900 THB.
    reader = DuckDBAsOfReader(universe_store, read_only=True)
    result = build_universe(
        reader,
        _DEFAULT_CFG,
        date(2024, 2, 10),
        max_position_weight=Decimal("0.15"),
        capital=Decimal("50000"),
        board_lot_size=100,
    )
    assert result.rejections["EXPENSIVE"] == "HIGH_PRICE"


def test_every_excluded_symbol_has_exactly_one_reason(universe_store: Path) -> None:
    reader = DuckDBAsOfReader(universe_store, read_only=True)
    result = build_universe(reader, _DEFAULT_CFG, date(2024, 2, 10))
    excluded = set(result.rejections)
    included = set(result.symbols)
    assert excluded.isdisjoint(included)
    assert all(isinstance(v, str) for v in result.rejections.values())


def test_universe_composition_stable_under_rerun(universe_store: Path) -> None:
    reader = DuckDBAsOfReader(universe_store, read_only=True)
    r1 = build_universe(reader, _DEFAULT_CFG, date(2024, 2, 10))
    r2 = build_universe(reader, _DEFAULT_CFG, date(2024, 2, 10))
    assert r1.symbols == r2.symbols
    assert r1.rejections == r2.rejections
    assert r1.config_hash == r2.config_hash


def test_panel_includes_expected_columns_and_rows(universe_store: Path) -> None:
    reader = DuckDBAsOfReader(universe_store, read_only=True)
    panel = build_universe_panel(reader, _DEFAULT_CFG, date(2024, 2, 5), date(2024, 2, 9))
    assert set(panel.columns) == {"date", "symbol", "in_universe", "reason"}
    assert panel.filter(panel["symbol"] == "LIQUID")["in_universe"].all()


def test_panel_builds_reasonably_fast_for_a_short_window(universe_store: Path) -> None:
    reader = DuckDBAsOfReader(universe_store, read_only=True)
    start = time.monotonic()
    build_universe_panel(reader, _DEFAULT_CFG, date(2024, 1, 15), date(2024, 2, 15))
    elapsed = time.monotonic() - start
    assert elapsed < 10
