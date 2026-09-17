"""`mqf data verify`: runs every check, applies waivers, persists and reports findings.

Severity discipline (C3 trap): `error` is reserved for conditions that make a
backtest wrong; `warning` is for conditions that make it uncertain. Waivers
are deliberate and time-boxed — an expired waiver stops suppressing and is
reported as such, there is no permanent waiver.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from mqf.config.loader import load_quality_waivers
from mqf.config.schema import AppConfig, QualityWaiver
from mqf.data.quality.checks import Issue, build_checks
from mqf.data.store.schema import get_connection
from mqf.logging import get_logger

logger = get_logger(__name__)

_SEVERITY_RANK = {"warning": 1, "error": 2}


@dataclass(frozen=True)
class EvaluatedIssue:
    issue: Issue
    waived: bool
    waiver_reason: str | None


@dataclass(frozen=True)
class QualityResult:
    issues: tuple[EvaluatedIssue, ...]
    report_dir: Path
    computed_at: datetime

    def has_unwaived_at_or_above(self, severity: str) -> bool:
        threshold = _SEVERITY_RANK[severity]
        return any(
            not ei.waived and _SEVERITY_RANK[ei.issue.severity] >= threshold for ei in self.issues
        )

    def to_json_dict(self) -> dict[str, object]:
        return {
            "computed_at": self.computed_at.isoformat(),
            "issue_count": len(self.issues),
            "issues": [
                {
                    "check_id": ei.issue.check_id,
                    "severity": ei.issue.severity,
                    "table": ei.issue.table,
                    "symbol": ei.issue.symbol,
                    "trade_date": ei.issue.trade_date.isoformat() if ei.issue.trade_date else None,
                    "detail": ei.issue.detail,
                    "waived": ei.waived,
                    "waiver_reason": ei.waiver_reason,
                }
                for ei in self.issues
            ],
        }

    def summary_text(self) -> str:
        unwaived = [ei for ei in self.issues if not ei.waived]
        errors = sum(1 for ei in unwaived if ei.issue.severity == "error")
        warnings = sum(1 for ei in unwaived if ei.issue.severity == "warning")
        waived = len(self.issues) - len(unwaived)
        lines = [
            f"data quality: {errors} error(s), {warnings} warning(s), {waived} waived, "
            f"{len(self.issues)} total findings"
        ]
        for ei in self.issues:
            marker = "WAIVED" if ei.waived else ei.issue.severity.upper()
            loc = ei.issue.symbol or ei.issue.table or ""
            when = f" @ {ei.issue.trade_date}" if ei.issue.trade_date else ""
            lines.append(f"  [{marker}] {ei.issue.check_id} {loc}{when}: {ei.issue.detail}")
        return "\n".join(lines)


def _scope_matches(scope: str, issue: Issue) -> bool:
    if scope == "*":
        return True
    if ":" not in scope:
        return issue.symbol == scope
    symbol, _, date_range = scope.partition(":")
    if issue.symbol != symbol:
        return False
    if issue.trade_date is None or ".." not in date_range:
        return True
    start_str, end_str = date_range.split("..", 1)
    start = date.fromisoformat(start_str)
    end = date.fromisoformat(end_str)
    return start <= issue.trade_date <= end


def _find_waiver(issue: Issue, waivers: list[QualityWaiver], today: date) -> QualityWaiver | None:
    for waiver in waivers:
        if waiver.check_id != issue.check_id:
            continue
        if waiver.expires_on < today:
            continue
        if _scope_matches(waiver.scope, issue):
            return waiver
    return None


def _persist_issues(conn_path: Path, issues: list[Issue], detected_at: datetime) -> None:
    cols = "issue_id, check_id, severity, table_name, symbol, trade_date, detail, detected_at"
    with get_connection(conn_path, read_only=False) as conn:
        for issue in issues:
            conn.execute(
                f"INSERT INTO meta_quality_issue ({cols}) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    str(uuid.uuid4()),
                    issue.check_id,
                    issue.severity,
                    issue.table,
                    issue.symbol,
                    issue.trade_date,
                    issue.detail,
                    detected_at,
                ],
            )


def _write_report(result: QualityResult) -> None:
    result.report_dir.mkdir(parents=True, exist_ok=True)
    (result.report_dir / "report.json").write_text(
        json.dumps(result.to_json_dict(), indent=2), encoding="utf-8"
    )
    (result.report_dir / "report.md").write_text(
        "# Data quality report\n\n"
        f"Computed at: {result.computed_at.isoformat()}\n\n"
        "```\n" + result.summary_text() + "\n```\n",
        encoding="utf-8",
    )


def run_quality_suite(cfg: AppConfig, *, report_dir: Path | None = None) -> QualityResult:
    """Run every check against `cfg.paths.store`, apply waivers, persist, and write a report."""
    checks = build_checks(cfg)
    today = date.today()

    with get_connection(cfg.paths.store, read_only=True) as conn:
        raw_issues: list[Issue] = []
        for check in checks:
            found = check.run(conn)
            logger.debug("quality_check_ran", check_id=check.id, issues=len(found))
            raw_issues.extend(found)

    try:
        waivers = load_quality_waivers()
    except FileNotFoundError:
        waivers = []

    evaluated = []
    for issue in raw_issues:
        waiver = _find_waiver(issue, waivers, today)
        evaluated.append(
            EvaluatedIssue(
                issue=issue,
                waived=waiver is not None,
                waiver_reason=waiver.reason if waiver else None,
            )
        )

    computed_at = datetime.now()
    _persist_issues(cfg.paths.store, raw_issues, computed_at)

    resolved_report_dir = report_dir or (
        cfg.paths.runs / "quality" / computed_at.strftime("%Y%m%dT%H%M%S")
    )
    result = QualityResult(
        issues=tuple(evaluated), report_dir=resolved_report_dir, computed_at=computed_at
    )
    _write_report(result)
    return result
