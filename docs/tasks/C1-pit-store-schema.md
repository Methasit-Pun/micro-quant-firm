# C1 — Bitemporal DuckDB schema and migrations

| | |
|---|---|
| **Version** | v0.1 |
| **Epic** | C — Store |
| **Size** | M (1–2 days) |
| **Depends on** | A2 |
| **Blocks** | B1–B5, C2, C3, C4 |

## Objective

Create the DuckDB schema described in [DATA-MODEL.md](../DATA-MODEL.md), with migrations, the
Parquet lake layout, and snapshot hashing.

## Why it matters

This schema is what makes look-ahead bias structurally impossible rather than a matter of
discipline. Retrofitting `knowledge_date` onto a populated store is a rewrite of every ingest
path and every query, so it is built first and correctly.

## Scope

**In:** table DDL, migration runner, lake directory conventions, `meta_*` tables, snapshot hashing,
a store bootstrap command.
**Out:** ingesting any data (Epic B), reading it back (C2).

## Interface

```python
# mqf/data/store/schema.py
def create_store(path: Path) -> None: ...
def migrate(path: Path, target_version: int | None = None) -> MigrationResult: ...
def current_schema_version(path: Path) -> int: ...

# mqf/data/store/snapshot.py
def compute_snapshot_hash(conn: duckdb.DuckDBPyConnection) -> SnapshotInfo: ...

@dataclass(frozen=True)
class SnapshotInfo:
    snapshot_hash: str
    per_table: Mapping[str, TableStat]   # row_count, max_knowledge_date, pk_hash
    computed_at: datetime
```

## Detailed requirements

1. Implement every table in [DATA-MODEL.md §2](../DATA-MODEL.md): `dim_security`,
   `fact_price_eod`, `fact_corporate_action`, `fact_investor_flow`, `fact_fundamental`,
   `fact_announcement`, `fact_index_membership`, `dim_trading_calendar`, and the `meta_*` tables.
2. **Every fact table carries `knowledge_date NOT NULL` and `ingested_at NOT NULL`.** Enforce with
   a schema test that iterates `information_schema` and fails on any `fact_*` table missing them —
   so a future table added without them cannot merge.
3. Money and price columns are `DECIMAL`, never `DOUBLE`. Volumes are `BIGINT`.
4. Primary keys as specified. DuckDB does not enforce all constraints the way Postgres does, so
   add a `check_duplicates()` routine run by `mqf data verify`.
5. **Forward-only numbered migrations** in `mqf/data/store/migrations/NNN_description.sql`, with
   a `meta_schema_version` table. No down-migrations: the store is rebuildable from the lake, so
   the recovery path is rebuild, not rollback.
6. Lake layout `data/raw/<source>/<dataset>/fetch_date=YYYY-MM-DD/part-*.parquet`; provide
   `lake_path(source, dataset, fetch_date)` so no ingest task hand-builds a path.
7. Snapshot hash per [DATA-MODEL.md §4](../DATA-MODEL.md): SHA-256 over per-table name, row count,
   max `knowledge_date`, and a hash of sorted primary keys. Stable across DuckDB restarts and
   independent of row insertion order.
8. Useful indexes on `(symbol, trade_date)` and `(knowledge_date)` for the hot read paths.
9. `create_store` is idempotent; running it on an existing store migrates rather than destroying.

## Acceptance criteria

- [ ] `mqf data refresh` on a clean machine creates the store and applies all migrations
- [ ] Schema test fails if any `fact_*` table lacks `knowledge_date` or `ingested_at`
- [ ] Inserting the same rows in a different order yields the same `snapshot_hash`
- [ ] Adding one row changes `snapshot_hash`
- [ ] Re-running `create_store` on a populated store preserves all data
- [ ] `migrate` from an empty store to head, and from version N to head, both succeed

## Tests

`tests/unit/store/`: schema invariants, migration idempotency, snapshot hash stability and
sensitivity, decimal type preservation, duplicate detection.

## Traps

- DuckDB `DECIMAL` has a precision limit; `DECIMAL(24,4)` on fundamentals is deliberate because
  Thai revenue figures in full baht are large.
- Do not add an `updated_at` column with update semantics anywhere. Restatements are **inserts**
  ([DATA-MODEL.md §1](../DATA-MODEL.md)); an update column invites someone to overwrite history.
- Keep the connection open in read-only mode for research paths, so a stray write from a notebook
  cannot corrupt the store mid-analysis.

## Config touched

`config/base.yaml`: `paths.store`, `paths.lake`, `paths.runs`.
