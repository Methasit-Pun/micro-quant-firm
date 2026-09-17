"""``meta_ingest_run`` helpers: start, finish, and fail a run (B1 requirement 7).

Every ingest function opens a run record at the start, marks it ``completed``
on success, or ``failed`` on error. A run left in ``running`` state from a
previous process is marked ``failed`` on the next call to ``mark_stale_runs_failed``,
satisfying B1's restartability requirement.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any

import duckdb

from mqf.logging import get_logger

logger = get_logger(__name__)


def new_run_id() -> str:
    """Return a new UUID4 run identifier."""
    return str(uuid.uuid4())


def start_run(
    conn: duckdb.DuckDBPyConnection,
    run_id: str,
    source: str,
    dataset: str,
    params: dict[str, Any] | None = None,
) -> None:
    """Insert a ``running`` row into ``meta_ingest_run``."""
    conn.execute(
        """
        INSERT INTO meta_ingest_run (run_id, source, dataset, started_at, status, params)
        VALUES (?, ?, ?, ?, 'running', ?)
        """,
        [run_id, source, dataset, datetime.now(timezone.utc), json.dumps(params or {})],
    )


def finish_run(
    conn: duckdb.DuckDBPyConnection,
    run_id: str,
    rows_written: int,
) -> None:
    """Mark a run as ``completed``."""
    conn.execute(
        """
        UPDATE meta_ingest_run
        SET finished_at = ?, rows_written = ?, status = 'completed'
        WHERE run_id = ?
        """,
        [datetime.now(timezone.utc), rows_written, run_id],
    )


def fail_run(
    conn: duckdb.DuckDBPyConnection,
    run_id: str,
    error: str,
) -> None:
    """Mark a run as ``failed`` with an error message."""
    conn.execute(
        """
        UPDATE meta_ingest_run
        SET finished_at = ?, status = 'failed', error = ?
        WHERE run_id = ?
        """,
        [datetime.now(timezone.utc), error[:2000], run_id],
    )


def mark_stale_runs_failed(
    conn: duckdb.DuckDBPyConnection,
    source: str,
    dataset: str,
) -> int:
    """Mark any ``running`` runs from a previous process as ``failed``.

    Called at the start of each ingest to clean up after a crash.
    Returns the number of runs that were updated.
    """
    result = conn.execute(
        """
        UPDATE meta_ingest_run
        SET status = 'failed', error = 'interrupted: process did not finish'
        WHERE source = ? AND dataset = ? AND status = 'running'
        """,
        [source, dataset],
    )
    count = result.rowcount if hasattr(result, "rowcount") else 0
    if count:
        logger.warning(
            "stale_runs_marked_failed",
            source=source,
            dataset=dataset,
            count=count,
        )
    return count


def last_max_date(
    conn: duckdb.DuckDBPyConnection,
    table: str,
    date_column: str,
    source: str | None = None,
) -> Any | None:
    """Return the maximum date in *table.date_column*, filtered by source if given.

    Used to determine the incremental window: ``ingest --since max_date - 5 days``.
    """
    where = "WHERE source = ?" if source else ""
    args: list[str] = [source] if source else []
    row = conn.execute(
        f"SELECT MAX({date_column}) FROM {table} {where}",  # noqa: S608
        args,
    ).fetchone()
    return row[0] if row else None
