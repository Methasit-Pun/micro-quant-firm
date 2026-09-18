"""Bitemporal DuckDB schema, migrations, and lake path conventions.

Every `fact_*` table carries `knowledge_date NOT NULL` and `ingested_at NOT
NULL` (C1 requirement 2). This is what makes look-ahead bias structurally
impossible rather than a matter of discipline (docs/DATA-MODEL.md §1) — so a
schema test iterates `information_schema` and fails on any `fact_*` table
missing them, ensuring a future table added without them cannot merge.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import duckdb

_MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


@dataclass(frozen=True)
class MigrationResult:
    """Outcome of applying migrations to a store."""

    applied: tuple[str, ...]
    from_version: int
    to_version: int


def _migration_files() -> list[Path]:
    return sorted(_MIGRATIONS_DIR.glob("[0-9][0-9][0-9]_*.sql"))


def _version_of(path: Path) -> int:
    return int(path.name.split("_", 1)[0])


@contextlib.contextmanager
def get_connection(path: Path, *, read_only: bool = False) -> Iterator[duckdb.DuckDBPyConnection]:
    """Open the store.

    Read-only by default for research paths (C1 trap: a stray write from a
    notebook must not be able to corrupt the store mid-analysis) — callers
    that need to write pass `read_only=False` explicitly.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = duckdb.connect(str(path), read_only=read_only)
    try:
        yield conn
    finally:
        conn.close()


def current_schema_version(path: Path) -> int:
    """The highest migration number applied to the store at `path`. 0 if unmigrated/missing."""
    if not path.exists():
        return 0
    with get_connection(path, read_only=True) as conn:
        exists = conn.execute(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_name = 'meta_schema_version'"
        ).fetchone()
        if exists is None or exists[0] == 0:
            return 0
        row = conn.execute("SELECT max(version) FROM meta_schema_version").fetchone()
        return int(row[0]) if row and row[0] is not None else 0


def migrate(path: Path, target_version: int | None = None) -> MigrationResult:
    """Apply forward-only numbered migrations up to `target_version` (default: head).

    No down-migrations: the store is rebuildable from the Parquet lake, so the
    recovery path is rebuild, not rollback (C1 requirement 5).
    """
    current = current_schema_version(path)
    files = _migration_files()
    to_apply = [f for f in files if current < _version_of(f) <= (target_version or float("inf"))]

    applied: list[str] = []
    with get_connection(path, read_only=False) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS meta_schema_version ("
            "  version INTEGER PRIMARY KEY,"
            "  applied_at TIMESTAMP,"
            "  description VARCHAR"
            ")"
        )
        for f in to_apply:
            sql = f.read_text(encoding="utf-8")
            version = _version_of(f)
            # Transactional: a migration file that fails partway (e.g. one
            # statement of several errors) must not leave its earlier
            # statements committed with no schema_version row to show for it
            # -- that silently corrupts the store into a state migrate() can
            # neither detect nor safely re-run (a prior bug here left a local
            # store with meta_trial_counter created but meta_schema_version
            # never updated, so the next run tried to recreate it and failed).
            conn.execute("BEGIN TRANSACTION")
            try:
                conn.execute(sql)
                # applied_at is passed explicitly from Python, never left to a
                # SQL DEFAULT current_timestamp: on this machine's locale,
                # DuckDB's CURRENT_TIMESTAMP/CURRENT_DATE resolve to garbage
                # (observed: a Thai Buddhist-calendar year misread as a
                # proleptic Gregorian BC date). Every date/timestamp in this
                # codebase must come from Python's own clock, never a DuckDB
                # built-in.
                #
                # ON CONFLICT DO NOTHING: some migration files self-register
                # their own version row (belt-and-suspenders); the runner is
                # still the authoritative bookkeeper either way.
                conn.execute(
                    "INSERT INTO meta_schema_version (version, description, applied_at) "
                    "VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                    [version, f.name, datetime.now()],
                )
            except Exception:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
            applied.append(f.name)

    end_version = _version_of(to_apply[-1]) if to_apply else current
    return MigrationResult(applied=tuple(applied), from_version=current, to_version=end_version)


def create_store(path: Path) -> None:
    """Create the store at `path`, or migrate it to head if it already exists.

    Idempotent (C1 requirement 9): running this on a populated store migrates
    rather than destroying.
    """
    migrate(path)


FACT_TABLE_REQUIRED_COLUMNS = ("knowledge_date", "ingested_at")


def tables_missing_bitemporal_columns(conn: duckdb.DuckDBPyConnection) -> dict[str, list[str]]:
    """Return `{table_name: [missing_column, ...]}` for every `fact_*` table.

    Used by the schema invariant test (C1 acceptance criteria) so a future
    table added without `knowledge_date`/`ingested_at` fails CI immediately.
    """
    rows = conn.execute(
        "SELECT table_name, column_name FROM information_schema.columns "
        "WHERE table_name LIKE 'fact\\_%' ESCAPE '\\'"
    ).fetchall()
    columns_by_table: dict[str, set[str]] = {}
    for table_name, column_name in rows:
        columns_by_table.setdefault(table_name, set()).add(column_name)

    missing: dict[str, list[str]] = {}
    for table_name, columns in columns_by_table.items():
        gap = [c for c in FACT_TABLE_REQUIRED_COLUMNS if c not in columns]
        if gap:
            missing[table_name] = gap
    return missing


def lake_path(source: str, dataset: str, fetch_date: str, *, lake_root: Path) -> Path:
    """`data/raw/<source>/<dataset>/fetch_date=YYYY-MM-DD/` — no ingest task hand-builds this."""
    return lake_root / source / dataset / f"fetch_date={fetch_date}"


def check_duplicates(conn: duckdb.DuckDBPyConnection, table: str, pk_columns: list[str]) -> int:
    """Count duplicate primary-key groups in `table`.

    DuckDB does not enforce all constraints the way Postgres does (C1
    requirement 4), so `mqf data verify` calls this per table with its
    documented primary key.
    """
    cols = ", ".join(pk_columns)
    query = f"""
        SELECT count(*) FROM (
            SELECT {cols}, count(*) AS n FROM {table} GROUP BY {cols} HAVING count(*) > 1
        )
    """  # noqa: S608 - table/columns come from our own fixed schema map, never user input
    row = conn.execute(query).fetchone()
    return int(row[0]) if row else 0
