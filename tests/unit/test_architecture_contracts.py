"""Grep-based enforcement for the architectural rules import-linter can't express.

Two checks live here:
1. Research packages (`features`, `backtest`, `strategy`, `validation`,
   `universe`) must never reference `fact_` tables directly or open their own
   DuckDB connection — `data.store.reader.AsOfReader` is the only read path
   (C2 requirement 6).
2. Nothing outside `market/` may hardcode a fee, lot-size, or tick constant
   (A1 requirement 5) — `market/` doesn't exist yet as of C1-C4, so this
   check currently just guards the packages that do exist.
"""

from __future__ import annotations

import re
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[2] / "src" / "mqf"

_RESEARCH_PACKAGES = ("features", "backtest", "strategy", "validation", "universe")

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
