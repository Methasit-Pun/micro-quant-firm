"""G2 -- the persistent trial counter and the append-only research journal.

See docs/tasks/G2-overfit-statistics.md requirements 1-2 and
docs/tasks/G4-strategy-registry-gate.md requirement 5. Counting is automatic
(every gauntlet run calls `record`) and by theme, not spec_hash, because
twelve variants of one idea are twelve trials of that idea. There is no
reset path: the discomfort a growing counter eventually produces is the
mechanism working, not a bug to route around (see the task's Traps section).
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from mqf.data.store.schema import get_connection, migrate

_JOURNAL_HEADER = "# Research journal\n\nAppend-only. One entry per gauntlet run.\n\n"


class TrialCounter:
    """Persists trial counts in the point-in-time store's `meta_trial_counter` table.

    Uses the same DuckDB file as the market data store (a single-operator
    system has exactly one store), but writes only to a `meta_*` table --
    never a `fact_*` table -- so it is out of scope for point-in-time
    correctness and excluded from the data snapshot hash.
    """

    def __init__(self, store_path: Path) -> None:
        self._store_path = store_path
        migrate(store_path)

    def record(self, theme: str, spec_hash: str, note: str, oos_sharpe: float | None = None) -> int:
        """Log one trial for `theme` and return the new count for that theme."""
        with get_connection(self._store_path, read_only=False) as conn:
            conn.execute(
                "INSERT INTO meta_trial_counter (theme, spec_hash, note, oos_sharpe, recorded_at) "
                "VALUES (?, ?, ?, ?, ?)",
                [theme, spec_hash, note, oos_sharpe, datetime.now()],
            )
            row = conn.execute(
                "SELECT count(*) FROM meta_trial_counter WHERE theme = ?", [theme]
            ).fetchone()
        return int(row[0]) if row else 0

    def count(self, theme: str) -> int:
        with get_connection(self._store_path, read_only=True) as conn:
            row = conn.execute(
                "SELECT count(*) FROM meta_trial_counter WHERE theme = ?", [theme]
            ).fetchone()
        return int(row[0]) if row and row[0] is not None else 0

    def sharpe_variance(self, theme: str) -> float:
        """Variance of historical OOS Sharpe ratios recorded for `theme`.

        Feeds `overfit.deflated_sharpe_ratio`'s `variance_of_trial_sharpes`.
        Returns 0.0 with fewer than 2 recorded values, which is the correct
        "no deflation possible yet" input -- `_expected_max_sharpe_under_null`
        treats variance <= 0 as no multiple-testing benchmark to deflate
        against, which is honest for a theme's first trial.
        """
        with get_connection(self._store_path, read_only=True) as conn:
            rows = conn.execute(
                "SELECT oos_sharpe FROM meta_trial_counter "
                "WHERE theme = ? AND oos_sharpe IS NOT NULL",
                [theme],
            ).fetchall()
        values = [float(r[0]) for r in rows]
        if len(values) < 2:
            return 0.0
        m = sum(values) / len(values)
        return float(sum((v - m) ** 2 for v in values) / (len(values) - 1))


def append_journal(journal_path: Path, **fields: object) -> None:
    """Append one entry to `runs/journal.md`. Creates the file (with header) on first use."""
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    is_new = not journal_path.exists()
    lines = [f"## {datetime.now().isoformat(timespec='seconds')}"]
    for key, value in fields.items():
        lines.append(f"- **{key}**: {value}")
    lines.append("")
    with journal_path.open("a", encoding="utf-8") as f:
        if is_new:
            f.write(_JOURNAL_HEADER)
        f.write("\n".join(lines) + "\n")


def record_holdout_use(
    counter: TrialCounter,
    journal_path: Path,
    *,
    theme: str,
    spec_hash: str,
    reason: str,
    oos_sharpe: float | None = None,
) -> int:
    """Record a `--use-holdout` run: increments the theme's trial count and warns.

    Returns the new trial count so the caller can print
    "this strategy has now touched the holdout N times" (G1 requirement 4).
    """
    count = counter.record(theme, spec_hash, note=f"HOLDOUT USE: {reason}", oos_sharpe=oos_sharpe)
    append_journal(
        journal_path,
        event="holdout_use",
        theme=theme,
        spec_hash=spec_hash,
        reason=reason,
        trials_used=count,
    )
    return count
