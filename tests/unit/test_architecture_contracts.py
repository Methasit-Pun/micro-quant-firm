"""Grep-based enforcement for the architectural rules import-linter can't express.

Checks live here:
1. Research packages (`features`, `backtest`, `strategy`, `validation`,
   `universe`) must never reference `fact_` tables directly or open their own
   DuckDB connection — `data.store.reader.AsOfReader` is the only read path
   (C2 requirement 6).
2. Only `data.store` may open a DuckDB connection at all.
3. Nothing outside `market/` may hardcode SET's tick-size ladder, fee rates,
   or board lot size (A1 requirement 5; ARCHITECTURE.md D6) — the values
   must come from `MarketConfig`/`CostConfig` (config/market.yaml,
   config/costs.yaml), the single source of truth. The tick check is what
   would have caught `backtest/execution.py` once re-deriving an
   "approximate" copy of the ladder locally instead of calling
   `market.rules.tick_size`.
"""

from __future__ import annotations

import re
from pathlib import Path

from mqf.config.loader import load_config

SRC_ROOT = Path(__file__).resolve().parents[2] / "src" / "mqf"

_RESEARCH_PACKAGES = ("features", "backtest", "strategy", "validation", "universe")
_MARKET_PACKAGE = "market"
_CONFIG_PACKAGE = "config"

_FORBIDDEN_PATTERNS = (
    re.compile(r"\bFROM\s+fact_\w+", re.IGNORECASE),
    re.compile(r"\bfact_\w+\b"),
    re.compile(r"duckdb\.connect\("),
)


def _python_files(package: str) -> list[Path]:
    pkg_dir = SRC_ROOT / package
    if not pkg_dir.exists():
        return []
    return list(pkg_dir.rglob("*.py"))


def test_research_packages_never_reference_fact_tables_or_connect_directly() -> None:
    violations: list[str] = []
    for package in _RESEARCH_PACKAGES:
        for path in _python_files(package):
            text = path.read_text(encoding="utf-8")
            for pattern in _FORBIDDEN_PATTERNS:
                if pattern.search(text):
                    violations.append(f"{path.relative_to(SRC_ROOT)}: matched {pattern.pattern!r}")
    assert violations == [], "research code must read only via AsOfReader:\n" + "\n".join(
        violations
    )


def test_only_data_store_may_call_duckdb_connect() -> None:
    allowed_dir = SRC_ROOT / "data" / "store"
    violations: list[str] = []
    for path in SRC_ROOT.rglob("*.py"):
        if allowed_dir in path.parents:
            continue
        text = path.read_text(encoding="utf-8")
        if "duckdb.connect(" in text:
            violations.append(str(path.relative_to(SRC_ROOT)))
    assert violations == [], "only mqf.data.store may open a DuckDB connection:\n" + "\n".join(
        violations
    )


def test_the_grep_check_actually_catches_a_violation(tmp_path: Path) -> None:
    """Prove the pattern-matching logic itself would fail CI on a real violation.

    (Not a live-src assertion — planting a bad import in `src/mqf/features`
    just to test the test would itself be the violation.)
    """
    bad_file = tmp_path / "leaky.py"
    bad_file.write_text("df = conn.execute('SELECT * FROM fact_price_eod')\n", encoding="utf-8")
    text = bad_file.read_text(encoding="utf-8")
    assert any(pattern.search(text) for pattern in _FORBIDDEN_PATTERNS)

    clean_file = tmp_path / "clean.py"
    clean_file.write_text(
        "df = reader.prices(['PTT'], start, end, as_of=as_of)\n", encoding="utf-8"
    )
    text = clean_file.read_text(encoding="utf-8")
    assert not any(pattern.search(text) for pattern in _FORBIDDEN_PATTERNS)


def test_tick_ladder_is_not_hardcoded_outside_market() -> None:
    """MarketConfig.tick_table (config/market.yaml) is the only place SET's
    tick sizes may be defined. A file outside `market/` reproducing most of
    the ladder as literals is a second implementation waiting to disagree
    with the first — exactly what `_estimate_tick` was in execution.py.

    A single shared value (e.g. "0.01") is too common to flag alone, so this
    only fires when several ladder values co-occur in the same file.
    """
    cfg = load_config()
    tick_values = [str(band.tick_thb) for band in cfg.market.tick_table]
    literal_patterns = [re.compile(re.escape(f'"{v}"')) for v in tick_values]

    violations: list[str] = []
    for path in SRC_ROOT.rglob("*.py"):
        parts = path.relative_to(SRC_ROOT).parts
        if parts[0] in (_MARKET_PACKAGE, _CONFIG_PACKAGE):
            continue
        text = path.read_text(encoding="utf-8")
        hits = sum(1 for pattern in literal_patterns if pattern.search(text))
        if hits >= 4:
            violations.append(
                f"{path.relative_to(SRC_ROOT)}: {hits}/{len(tick_values)} SET tick "
                "sizes appear as literals — use mqf.market.rules.tick_size instead"
            )
    assert violations == [], (
        "tick sizes must come from MarketConfig, not be re-derived:\n" + "\n".join(violations)
    )


def test_fee_rates_are_not_hardcoded_outside_market() -> None:
    """CostConfig (config/costs.yaml) is the only place SET fee rates may be defined.

    Mirrors `test_tick_ladder_is_not_hardcoded_outside_market`: a single
    distinctive-looking rate (e.g. "0.07" for VAT) is too easy to hit by
    accident, so this only fires when several of the configured rates
    co-occur in the same file — the signature of a second, hand-copied
    implementation of the cost model rather than a call to
    `mqf.market.costs`.
    """
    cfg = load_config()
    costs = cfg.costs
    fee_values = [
        str(costs.commission_rate),
        str(costs.commission_min_thb),
        str(costs.trading_fee_rate),
        str(costs.clearing_fee_rate),
        str(costs.regulatory_fee_rate),
        str(costs.vat_rate),
    ]
    literal_patterns = [re.compile(re.escape(f'"{v}"')) for v in fee_values]

    violations: list[str] = []
    for path in SRC_ROOT.rglob("*.py"):
        parts = path.relative_to(SRC_ROOT).parts
        if parts[0] in (_MARKET_PACKAGE, _CONFIG_PACKAGE):
            continue
        text = path.read_text(encoding="utf-8")
        hits = sum(1 for pattern in literal_patterns if pattern.search(text))
        if hits >= 2:
            violations.append(
                f"{path.relative_to(SRC_ROOT)}: {hits}/{len(fee_values)} SET fee rates "
                "appear as literals — use mqf.market.costs instead"
            )
    assert violations == [], (
        "fee rates must come from CostConfig, not be re-derived:\n" + "\n".join(violations)
    )


def test_board_lot_size_is_not_hardcoded_outside_market() -> None:
    """MarketConfig.board_lot_size (config/market.yaml) is the only source of the SET
    board lot. A bare `100` is too common a number to grep for on its own, so this
    looks specifically for the lot-rounding shapes (`qty // 100`, `qty % 100`,
    `Decimal("100")`) that a hand-rolled reimplementation of
    `market.rules.board_lot`/`lots_affordable` would use.
    """
    cfg = load_config()
    lot = cfg.market.board_lot_size
    lot_rounding_patterns = (
        re.compile(rf'Decimal\(\s*"{lot}"\s*\)'),
        re.compile(rf"//\s*{lot}\b"),
        re.compile(rf"%\s*{lot}\b"),
    )

    violations: list[str] = []
    for path in SRC_ROOT.rglob("*.py"):
        parts = path.relative_to(SRC_ROOT).parts
        if parts[0] in (_MARKET_PACKAGE, _CONFIG_PACKAGE):
            continue
        text = path.read_text(encoding="utf-8")
        for pattern in lot_rounding_patterns:
            if pattern.search(text):
                violations.append(
                    f"{path.relative_to(SRC_ROOT)}: matched {pattern.pattern!r} — "
                    "use mqf.market.rules.board_lot/lots_affordable instead"
                )
    assert violations == [], (
        "board lot size must come from MarketConfig, not be re-derived:\n" + "\n".join(violations)
    )
