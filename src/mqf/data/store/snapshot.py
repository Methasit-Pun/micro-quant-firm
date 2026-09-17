"""Content hashing of the store's state (docs/DATA-MODEL.md §4).

`snapshot_hash` is embedded in every run artifact so a result can be tied to
the exact data state that produced it — cheap enough to compute per run,
exact enough to catch a silent data change between two runs that otherwise
look identical.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

import duckdb

# Tables carrying knowledge_date that participate in the snapshot, with their
# documented primary key (docs/DATA-MODEL.md §2). dim_trading_calendar and
# meta_* tables are operational, not point-in-time facts, and are excluded.
_SNAPSHOT_TABLE_PKS: dict[str, tuple[str, ...]] = {
    "dim_security": ("symbol", "knowledge_date"),
    "fact_price_eod": ("symbol", "trade_date", "source"),
    "fact_corporate_action": ("symbol", "action_type", "ex_date"),
    "fact_investor_flow": ("trade_date", "investor_type", "market"),
    "fact_fundamental": ("symbol", "period_end", "period_type", "metric", "restatement_seq"),
    "fact_announcement": ("announcement_id",),
    "fact_index_membership": ("index_name", "symbol", "effective_from"),
}


@dataclass(frozen=True)
class TableStat:
    """Per-table contribution to the snapshot hash."""

    row_count: int
    max_knowledge_date: str | None
    pk_hash: str


@dataclass(frozen=True)
class SnapshotInfo:
    """The result of hashing the store's current state."""

    snapshot_hash: str
    per_table: Mapping[str, TableStat]
    computed_at: datetime


def _existing_tables(conn: duckdb.DuckDBPyConnection) -> set[str]:
    rows = conn.execute("SELECT table_name FROM information_schema.tables").fetchall()
    return {r[0] for r in rows}


def _table_stat(
    conn: duckdb.DuckDBPyConnection, table: str, pk_columns: tuple[str, ...]
) -> TableStat:
    count_row = conn.execute(f"SELECT count(*) FROM {table}").fetchone()  # noqa: S608
    row_count = count_row[0] if count_row else 0

    max_kd_row = conn.execute(f"SELECT max(knowledge_date) FROM {table}").fetchone()  # noqa: S608
    max_kd = max_kd_row[0].isoformat() if max_kd_row and max_kd_row[0] is not None else None

    cols = ", ".join(pk_columns)
    # Order by PK so the hash is independent of physical row insertion order.
    pk_rows = conn.execute(f"SELECT {cols} FROM {table} ORDER BY {cols}").fetchall()  # noqa: S608
    hasher = hashlib.sha256()
    for row in pk_rows:
        hasher.update("|".join(str(v) for v in row).encode("utf-8"))
        hasher.update(b"\n")
    pk_hash = hasher.hexdigest()

    return TableStat(row_count=row_count, max_knowledge_date=max_kd, pk_hash=pk_hash)


def compute_snapshot_hash(conn: duckdb.DuckDBPyConnection) -> SnapshotInfo:
    """Hash the store's content: per table, name + row count + max knowledge_date + PK hash."""
    existing = _existing_tables(conn)
    per_table: dict[str, TableStat] = {}
    for table, pk_columns in _SNAPSHOT_TABLE_PKS.items():
        if table not in existing:
            continue
        per_table[table] = _table_stat(conn, table, pk_columns)

    overall = hashlib.sha256()
    for table_name in sorted(per_table):
        stat = per_table[table_name]
        overall.update(table_name.encode("utf-8"))
        overall.update(str(stat.row_count).encode("utf-8"))
        overall.update(str(stat.max_knowledge_date).encode("utf-8"))
        overall.update(stat.pk_hash.encode("utf-8"))

    computed_at = datetime.now()
    return SnapshotInfo(
        snapshot_hash=overall.hexdigest(), per_table=per_table, computed_at=computed_at
    )
