# B1 — EOD price ingest

| | |
|---|---|
| **Version** | v0.1 |
| **Epic** | B — Data intake |
| **Size** | L (3–5 days) |
| **Depends on** | A2, C1 |
| **Blocks** | C2, C3, C4, all features |

## Objective

Fetch daily OHLCV plus traded value for every SET/mai security, land the raw payload in the
Parquet lake, and load it into `fact_price_eod` incrementally and idempotently.

## Why it matters

This is the base layer of every signal in the system. Its completeness determines whether a
backtest is measuring a strategy or measuring a data gap.

## Open question this task must resolve

**PRD Q2: which source is authoritative?** Evaluate and record the decision in
`config/sources.yaml` with a note. Candidates:

| Source | Pros | Cons |
|---|---|---|
| Broker export (Settrade or similar) | Matches what you can actually trade; usually includes halts | Manual export, format may change |
| SET website downloads | Authoritative, includes official ceiling/floor | Scraping terms must be checked; rate limits |
| `yfinance` `.BK` tickers | Trivial to start | **Adjusted prices only in some fields, no delisted names, silent gaps** — usable as a cross-check, dangerous as the sole source |

Recommendation: pick one authoritative source and keep a second as a reconciliation source
([C3](C3-data-quality-checks.md) cross-checks them). Do not merge them into one series silently.

## Scope

**In:** source adapter, lake write, typed transform, incremental load, backfill, resumability.
**Out:** adjustment (that is [C2](C2-asof-query-layer.md) at query time), quality rules (C3).

## Interface

```python
# mqf/data/sources/base.py
class PriceSource(Protocol):
    source_id: str
    def fetch(self, symbols: Sequence[str] | None, start: date, end: date) -> RawPayload: ...

# mqf/data/ingest/prices.py
def ingest_prices(cfg: AppConfig, since: date | None = None, dry_run: bool = False) -> IngestResult: ...
```

## Detailed requirements

1. **Lake first.** Write the raw payload to
   `data/raw/<source>/prices/fetch_date=YYYY-MM-DD/part-*.parquet` **before** parsing. A parsing
   bug must never require a refetch.
2. **Idempotent load.** Re-running for the same window produces the same store state. Use
   delete-then-insert on `(symbol, trade_date, source)`, in a transaction.
3. **Incremental by default:** `--since` defaults to `max(trade_date) - 5 days` to repair any
   late corrections, with `--full` available for a complete backfill.
4. `knowledge_date = trade_date`. EOD data is known after that session closes; the execution lag
   is modelled by the backtest engine ([E3](E3-backtest-core.md)), not smuggled in here.
5. Capture `prev_close`, and `ceiling`/`floor` where the source publishes them — required by
   [E2](E2-market-rules-engine.md) for price band checks. If unavailable, leave NULL and let E2
   derive them; do not guess and store a guess as fact.
6. Capture `is_halted` / SP / NP flags where available. A halted day is not a missing day.
7. **Restartability:** a crash mid-run leaves the store valid. Record start, finish, row counts,
   and status in `meta_ingest_run`; a crashed run is marked `failed` on the next start.
8. Respect the source rate limit from `config/sources.yaml`; exponential backoff on 429/5xx;
   a documented terms-of-use note in the adapter docstring (NFR8).
9. Log per run: symbols fetched, rows written, date range, symbols that returned nothing.
   The last of these is the early warning for a delisting or a symbol change.

## Acceptance criteria

- [ ] Full backfill over the configured history window completes and is resumable after a kill
- [ ] Re-running the same window changes no rows (assert an unchanged `snapshot_hash`)
- [ ] Raw files exist in the lake for every fetch date and are never modified
- [ ] Prices are stored **unadjusted**; a known split date shows the raw price jump
- [ ] A symbol suspended for a week has rows with `is_halted = true`, not missing rows
- [ ] `--dry-run` writes nothing
- [ ] Killing the process mid-load and re-running produces a consistent store

## Tests

`tests/unit/ingest/test_prices.py` with a recorded fixture payload: idempotency, transform
correctness, decimal preservation, halt flag mapping, resumability (simulate a crash between lake
write and store load). `tests/integration/` marked `slow` for a real small fetch.

## Traps

- **Symbol changes and mergers.** A SET ticker can be reused after a delisting. Key on symbol plus
  date and let [B2](B2-security-master.md) own identity; flag any symbol whose listing history has
  a gap.
- **`yfinance` returns adjusted closes** in some fields and unadjusted in others, and silently
  drops delisted names. If used at all, treat it as a cross-check source only.
- **Thai holidays** shift annually and include mid-year additions. Never infer trading days from
  the presence of rows; that is [B5](B5-trading-calendar.md).

## Config touched

`config/sources.yaml`: `prices.primary`, `prices.crosscheck`, endpoints, rate limits,
`history_start` (PRD Q3, proposed 2015-01-01).
