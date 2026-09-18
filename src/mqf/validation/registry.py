"""G4 -- the strategy registry: `meta_strategy_registry`.

See docs/tasks/G4-strategy-registry-gate.md requirements 1-3. Deliberately
has no dependency on `gate.py` (it takes plain fields, not a `GateVerdict`)
so `gate.py` can depend on this module without a cycle.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from mqf.data.store.schema import get_connection, migrate

VALID_STATUSES = ("CANDIDATE", "PASSED", "PROMOTED", "RETIRED", "REJECTED")


class PromotionRefused(RuntimeError):
    """Raised by `StrategyRegistry.promote` when the gate has not cleared this exact spec."""


@dataclass(frozen=True)
class RegistryEntry:
    strategy_id: str
    strategy_version: int
    status: str
    spec_hash: str | None
    theme: str | None
    trials_used: int
    last_verdict: str | None
    last_verdict_json: dict[str, object] | None
    verdict_at: datetime | None
    promoted_at: datetime | None
    updated_at: datetime

    @property
    def verdict_age_days(self) -> float | None:
        if self.verdict_at is None:
            return None
        return (datetime.now() - self.verdict_at).total_seconds() / 86400.0


class StrategyRegistry:
    """DuckDB-backed registry, one row per (strategy_id, strategy_version)."""

    def __init__(self, store_path: Path) -> None:
        self._store_path = store_path
        migrate(store_path)

    def record_verdict(
        self,
        *,
        strategy_id: str,
        strategy_version: int,
        spec_hash: str,
        theme: str,
        verdict: str,
        trials_used: int,
        verdict_json: dict[str, object],
    ) -> None:
        """Upsert the latest gate verdict. A PASS sets status PASSED; a FAIL leaves it CANDIDATE."""
        if verdict not in ("PASS", "FAIL"):
            raise ValueError(f"verdict must be PASS or FAIL, got {verdict!r}")
        status = "PASSED" if verdict == "PASS" else "CANDIDATE"
        now = datetime.now()
        with get_connection(self._store_path, read_only=False) as conn:
            conn.execute(
                """
                INSERT INTO meta_strategy_registry
                    (strategy_id, strategy_version, status, spec_hash, theme, trials_used,
                     last_verdict, last_verdict_json, verdict_at, promoted_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                ON CONFLICT (strategy_id, strategy_version) DO UPDATE SET
                    status = excluded.status,
                    spec_hash = excluded.spec_hash,
                    theme = excluded.theme,
                    trials_used = excluded.trials_used,
                    last_verdict = excluded.last_verdict,
                    last_verdict_json = excluded.last_verdict_json,
                    verdict_at = excluded.verdict_at,
                    updated_at = excluded.updated_at
                """,
                [
                    strategy_id, strategy_version, status, spec_hash, theme, trials_used,
                    verdict, json.dumps(verdict_json, sort_keys=True, default=str), now, now,
                ],
            )

    def get(
        self, strategy_id: str, strategy_version: int, *, verdict_ttl_days: int = 180
    ) -> RegistryEntry | None:
        """Fetch the entry, reverting an expired PASSED verdict to CANDIDATE in place (req 3)."""
        with get_connection(self._store_path, read_only=False) as conn:
            row = conn.execute(
                "SELECT strategy_id, strategy_version, status, spec_hash, theme, trials_used, "
                "last_verdict, last_verdict_json, verdict_at, promoted_at, updated_at "
                "FROM meta_strategy_registry WHERE strategy_id = ? AND strategy_version = ?",
                [strategy_id, strategy_version],
            ).fetchone()
            if row is None:
                return None
            entry = _row_to_entry(row)
            if entry.status == "PASSED" and entry.verdict_age_days is not None:
                if entry.verdict_age_days > verdict_ttl_days:
                    conn.execute(
                        "UPDATE meta_strategy_registry SET status = 'CANDIDATE', updated_at = ? "
                        "WHERE strategy_id = ? AND strategy_version = ?",
                        [datetime.now(), strategy_id, strategy_version],
                    )
                    entry = _replace_status(entry, "CANDIDATE")
        return entry

    def list_all(self) -> list[RegistryEntry]:
        with get_connection(self._store_path, read_only=True) as conn:
            rows = conn.execute(
                "SELECT strategy_id, strategy_version, status, spec_hash, theme, trials_used, "
                "last_verdict, last_verdict_json, verdict_at, promoted_at, updated_at "
                "FROM meta_strategy_registry ORDER BY strategy_id, strategy_version"
            ).fetchall()
        return [_row_to_entry(r) for r in rows]

    def promote(self, strategy_id: str, strategy_version: int, current_spec_hash: str) -> None:
        """Mark PROMOTED. Refuses unless the latest verdict is PASS for this exact spec_hash.

        Raises `PromotionRefused` naming why: no verdict on record, the last
        verdict was FAIL, the verdict expired, or the spec has changed since
        (G4 requirement 2 -- editing a passed spec invalidates the verdict).
        """
        entry = self.get(strategy_id, strategy_version)
        if entry is None:
            raise PromotionRefused(
                f"{strategy_id} v{strategy_version} has no gauntlet verdict on record; "
                "run `mqf validate gauntlet` first."
            )
        if entry.status != "PASSED":
            raise PromotionRefused(
                f"{strategy_id} v{strategy_version} status is {entry.status!r}, not PASSED "
                f"(last verdict: {entry.last_verdict!r}). The gate must return PASS before "
                "promotion."
            )
        if entry.spec_hash != current_spec_hash:
            raise PromotionRefused(
                f"{strategy_id} v{strategy_version} was passed at spec_hash={entry.spec_hash!r}, "
                f"but the spec on disk now hashes to {current_spec_hash!r}. The spec changed "
                "since the PASS verdict -- re-run the gate."
            )
        with get_connection(self._store_path, read_only=False) as conn:
            conn.execute(
                "UPDATE meta_strategy_registry SET status = 'PROMOTED', promoted_at = ?, "
                "updated_at = ? WHERE strategy_id = ? AND strategy_version = ?",
                [datetime.now(), datetime.now(), strategy_id, strategy_version],
            )


def _row_to_entry(row: tuple[object, ...]) -> RegistryEntry:
    (
        strategy_id, strategy_version, status, spec_hash, theme, trials_used,
        last_verdict, last_verdict_json, verdict_at, promoted_at, updated_at,
    ) = row
    return RegistryEntry(
        strategy_id=strategy_id,  # type: ignore[arg-type]
        strategy_version=strategy_version,  # type: ignore[arg-type]
        status=status,  # type: ignore[arg-type]
        spec_hash=spec_hash,  # type: ignore[arg-type]
        theme=theme,  # type: ignore[arg-type]
        trials_used=trials_used,  # type: ignore[arg-type]
        last_verdict=last_verdict,  # type: ignore[arg-type]
        last_verdict_json=json.loads(str(last_verdict_json)) if last_verdict_json else None,
        verdict_at=verdict_at,  # type: ignore[arg-type]
        promoted_at=promoted_at,  # type: ignore[arg-type]
        updated_at=updated_at,  # type: ignore[arg-type]
    )


def _replace_status(entry: RegistryEntry, status: str) -> RegistryEntry:
    return RegistryEntry(
        strategy_id=entry.strategy_id,
        strategy_version=entry.strategy_version,
        status=status,
        spec_hash=entry.spec_hash,
        theme=entry.theme,
        trials_used=entry.trials_used,
        last_verdict=entry.last_verdict,
        last_verdict_json=entry.last_verdict_json,
        verdict_at=entry.verdict_at,
        promoted_at=entry.promoted_at,
        updated_at=entry.updated_at,
    )

