"""Waiver application, severity gating, and report output (C3 acceptance criteria)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from mqf.config.schema import QualityWaiver
from mqf.data.quality.checks import Issue
from mqf.data.quality.runner import EvaluatedIssue, QualityResult, _find_waiver, _write_report


def _issue(
    check_id: str = "Q-002", symbol: str = "BADOHLC", trade_date: date | None = None
) -> Issue:
    return Issue(check_id, "error", "fact_price_eod", symbol, trade_date, "bad")


def test_unwaived_issue_is_not_suppressed() -> None:
    waiver = _find_waiver(_issue(), [], date(2026, 1, 1))
    assert waiver is None


def test_active_waiver_suppresses_matching_issue() -> None:
    waivers = [
        QualityWaiver(
            check_id="Q-002", scope="BADOHLC", reason="known bad print", expires_on=date(2027, 1, 1)
        )
    ]
    waiver = _find_waiver(_issue(), waivers, date(2026, 1, 1))
    assert waiver is not None


def test_expired_waiver_stops_suppressing() -> None:
    waivers = [
        QualityWaiver(
            check_id="Q-002", scope="BADOHLC", reason="known bad print", expires_on=date(2025, 1, 1)
        )
    ]
    waiver = _find_waiver(_issue(), waivers, date(2026, 1, 1))
    assert waiver is None


def test_waiver_scope_wildcard_matches_any_symbol() -> None:
    waivers = [
        QualityWaiver(check_id="Q-002", scope="*", reason="blanket", expires_on=date(2027, 1, 1))
    ]
    waiver = _find_waiver(_issue(symbol="ANYTHING"), waivers, date(2026, 1, 1))
    assert waiver is not None


def test_waiver_scope_date_range() -> None:
    waivers = [
        QualityWaiver(
            check_id="Q-009",
            scope="AAV:2020-01-01..2020-06-30",
            reason="known suspension",
            expires_on=date(2027, 1, 1),
        )
    ]
    inside = Issue("Q-009", "warning", None, "AAV", date(2020, 3, 1), "stale")
    outside = Issue("Q-009", "warning", None, "AAV", date(2021, 3, 1), "stale")
    assert _find_waiver(inside, waivers, date(2026, 1, 1)) is not None
    assert _find_waiver(outside, waivers, date(2026, 1, 1)) is None


def test_has_unwaived_at_or_above_respects_waivers() -> None:
    result = QualityResult(
        issues=(
            EvaluatedIssue(issue=_issue(check_id="Q-002"), waived=False, waiver_reason=None),
            EvaluatedIssue(
                issue=Issue("Q-009", "warning", None, "X", None, "stale"),
                waived=True,
                waiver_reason="ok",
            ),
        ),
        report_dir=Path("."),
        computed_at=__import__("datetime").datetime(2026, 1, 1),
    )
    assert result.has_unwaived_at_or_above("error") is True
    assert result.has_unwaived_at_or_above("warning") is True

    result_all_waived = QualityResult(
        issues=(EvaluatedIssue(issue=_issue(check_id="Q-002"), waived=True, waiver_reason="ok"),),
        report_dir=Path("."),
        computed_at=__import__("datetime").datetime(2026, 1, 1),
    )
    assert result_all_waived.has_unwaived_at_or_above("error") is False


def test_write_report_produces_both_formats(tmp_path: Path) -> None:
    from datetime import datetime

    result = QualityResult(
        issues=(EvaluatedIssue(issue=_issue(), waived=False, waiver_reason=None),),
        report_dir=tmp_path / "report",
        computed_at=datetime(2026, 1, 1),
    )
    _write_report(result)
    assert (tmp_path / "report" / "report.md").exists()
    payload = json.loads((tmp_path / "report" / "report.json").read_text(encoding="utf-8"))
    assert payload["issue_count"] == 1
