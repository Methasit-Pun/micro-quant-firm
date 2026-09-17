# Data model — point-in-time store

Companion to [PRD.md](PRD.md) and [ARCHITECTURE.md](ARCHITECTURE.md).
Implemented by tasks [C1](tasks/C1-pit-store-schema.md) and [C2](tasks/C2-asof-query-layer.md).

## 1. The bitemporal rule

Every fact row carries two kinds of time:

| Column | Meaning |
|---|---|
| **Event time** (`trade_date`, `period_end`, `ex_date`, `published_at`) | When the thing happened or applies to |
| **Knowledge time** (`knowledge_date`) | The first date this system could have known the row |

All research reads filter `knowledge_date <= as_of`. This makes look-ahead bias structurally
impossible rather than a matter of care.

**Restatements are inserts, not updates.** If a company restates Q2 earnings in November, the
store holds both rows: the original with `knowledge_date = August`, the restatement with
`knowledge_date = November`. A backtest standing in September sees only the original.

`ingested_at` is also recorded on every row for operational debugging. It is never used by
research queries — only `knowledge_date` is.

### Setting `knowledge_date` correctly

| Data type | Rule |
|---|---|
| EOD prices | `trade_date` (available after close the same day; execution lag is handled by the engine, not the store) |
| Investor flows | `trade_date` (SET publishes after close) |
| Fundamentals | The filing's publication timestamp, **not** `period_end`. If unknown, use a documented conservative lag (default: 45 days after `period_end` for quarterly, 60 for annual) and flag the row `knowledge_date_estimated = true` |
| Corporate actions | Announcement date, not ex-date |
| Announcements | Publication timestamp from SET |
| Index membership | Effective date of the rebalance announcement |

Rows with `knowledge_date_estimated = true` must be reported by `mqf data verify`, since
they are the weakest link in any backtest that uses them.

## 2. Tables

### 2.1 `dim_security`

Security master. Slowly changing, versioned by `knowledge_date`.

| Column | Type | Notes |
|---|---|---|
| `symbol` | VARCHAR | SET ticker, e.g. `PTT` |
| `name_th` | VARCHAR | |
| `name_en` | VARCHAR | |
| `board` | VARCHAR | `SET` / `mai` |
| `sector` | VARCHAR | SET sector |
| `industry` | VARCHAR | SET industry group |
| `listing_date` | DATE | |
| `delisting_date` | DATE | NULL if still listed — **must be populated for dead names** |
| `delisting_reason` | VARCHAR | voluntary / merger / regulatory / bankruptcy |
| `par_value` | DECIMAL | |
| `isin` | VARCHAR | |
| `knowledge_date` | DATE | |
| `ingested_at` | TIMESTAMP | |

PK: `(symbol, knowledge_date)`

### 2.2 `fact_price_eod`

Raw, **unadjusted** OHLCV. Adjustment is computed at query time (D3 in ARCHITECTURE).

| Column | Type | Notes |
|---|---|---|
| `symbol` | VARCHAR | |
| `trade_date` | DATE | |
| `open`, `high`, `low`, `close` | DECIMAL(18,4) | raw traded prices |
| `prev_close` | DECIMAL(18,4) | official previous close used for price bands |
| `volume` | BIGINT | shares |
| `value_thb` | DECIMAL(20,2) | traded value |
| `trades` | INTEGER | nullable |
| `is_halted` | BOOLEAN | trading halt / SP flag |
| `ceiling`, `floor` | DECIMAL(18,4) | published daily limits where available |
| `source` | VARCHAR | adapter id |
| `knowledge_date` | DATE | = `trade_date` |
| `ingested_at` | TIMESTAMP | |

PK: `(symbol, trade_date, source)`

### 2.3 `fact_corporate_action`

| Column | Type | Notes |
|---|---|---|
| `symbol` | VARCHAR | |
| `action_type` | VARCHAR | `CASH_DIV` / `STOCK_DIV` / `SPLIT` / `REVERSE_SPLIT` / `RIGHTS` / `PAR_CHANGE` |
| `announce_date` | DATE | drives `knowledge_date` |
| `ex_date` | DATE | |
| `record_date` | DATE | nullable |
| `pay_date` | DATE | nullable |
| `value` | DECIMAL(18,6) | THB/share for dividends; ratio for splits |
| `ratio_from`, `ratio_to` | DECIMAL | for splits and stock dividends |
| `currency` | VARCHAR | default `THB` |
| `knowledge_date` | DATE | = `announce_date` |

PK: `(symbol, action_type, ex_date)`

**Adjustment factor** is derived, not stored:
`factor(t, as_of) = Π over actions with ex_date > t AND knowledge_date <= as_of`.
A backtest standing before a split announcement sees unsplit prices — which is correct.

### 2.4 `fact_investor_flow`

Daily investor-type breakdown published by SET. Market-level.

| Column | Type | Notes |
|---|---|---|
| `trade_date` | DATE | |
| `investor_type` | VARCHAR | `FOREIGN` / `INSTITUTION` / `PROPRIETARY` / `LOCAL_RETAIL` |
| `buy_value_thb` | DECIMAL(20,2) | |
| `sell_value_thb` | DECIMAL(20,2) | |
| `net_value_thb` | DECIMAL(20,2) | derived, stored for convenience |
| `market` | VARCHAR | `SET` / `mai` |
| `knowledge_date` | DATE | = `trade_date` |

PK: `(trade_date, investor_type, market)`

### 2.5 `fact_fundamental`

Long format so new metrics need no migration.

| Column | Type | Notes |
|---|---|---|
| `symbol` | VARCHAR | |
| `period_end` | DATE | |
| `period_type` | VARCHAR | `Q` / `FY` / `TTM` |
| `metric` | VARCHAR | e.g. `revenue`, `net_income`, `total_assets`, `receivables`, `equity`, `eps`, `ocf` |
| `value` | DECIMAL(24,4) | |
| `unit` | VARCHAR | `THB` / `ratio` / `shares` |
| `restatement_seq` | SMALLINT | 0 = original |
| `knowledge_date` | DATE | filing publication date, or estimated |
| `knowledge_date_estimated` | BOOLEAN | |
| `source` | VARCHAR | |

PK: `(symbol, period_end, period_type, metric, restatement_seq)`

### 2.6 `fact_announcement`

| Column | Type | Notes |
|---|---|---|
| `announcement_id` | VARCHAR | source id |
| `symbol` | VARCHAR | nullable for market-wide notices |
| `published_at` | TIMESTAMP | |
| `category` | VARCHAR | SET category code |
| `title_th`, `title_en` | VARCHAR | |
| `url` | VARCHAR | |
| `raw_text_path` | VARCHAR | path into the Parquet lake, nullable |
| `knowledge_date` | DATE | = date(`published_at`) |

PK: `(announcement_id)`

### 2.7 `fact_index_membership`

| Column | Type | Notes |
|---|---|---|
| `index_name` | VARCHAR | `SET50` / `SET100` / `sSET` / `SETHD` |
| `symbol` | VARCHAR | |
| `effective_from` | DATE | |
| `effective_to` | DATE | nullable |
| `knowledge_date` | DATE | announcement date of the rebalance |

PK: `(index_name, symbol, effective_from)`

### 2.8 `fact_short_sale` / `fact_program_trade` *(P2, v1.1)*

Post-2023 SET publications used for regime context. Same shape as flows:
`trade_date`, `symbol` (nullable for market level), `value_thb`, `pct_of_turnover`, `knowledge_date`.

### 2.9 `dim_trading_calendar`

| Column | Type | Notes |
|---|---|---|
| `calendar_date` | DATE | |
| `is_trading_day` | BOOLEAN | |
| `session` | VARCHAR | `FULL` / `HALF` / `CLOSED` |
| `holiday_name` | VARCHAR | nullable |

Source of truth for every date loop in the system. No component may infer trading days from
price data presence, because data gaps and holidays are then indistinguishable.

### 2.10 Operational tables

| Table | Purpose |
|---|---|
| `meta_ingest_run` | `run_id`, `source`, `started_at`, `finished_at`, `rows_written`, `status`, `error` |
| `meta_snapshot` | `snapshot_hash`, `computed_at`, per-table row counts and max dates |
| `meta_quality_issue` | `check_id`, `severity`, `table`, `symbol`, `trade_date`, `detail`, `detected_at` |
| `meta_strategy_registry` | `strategy_id`, `status`, `trials_used`, `last_verdict`, `promoted_at` (see [G4](tasks/G4-strategy-registry-gate.md)) |

## 3. The Parquet lake

Raw payloads are written before any transformation, so a parsing bug never costs a refetch and
the fetch is auditable.

```
data/raw/<source>/<dataset>/fetch_date=YYYY-MM-DD/part-*.parquet
data/raw/announcements/text/<announcement_id>.txt
```

Raw files are **never** deleted or rewritten. The store can be dropped and rebuilt from the lake
in full; this rebuild is an integration test ([C3](tasks/C3-data-quality-checks.md)).

## 4. Snapshot hashing

`snapshot_hash` = SHA-256 over, for each table: table name, row count, max `knowledge_date`, and
a hash of the sorted primary keys. Embedded in every run artifact so a result can be tied to the
exact data state that produced it. Cheap enough to compute per run; exact enough to catch a
silent data change between two runs that appear identical.

## 5. Query patterns

```sql
-- Prices as known on 2020-06-30, adjusted with only the actions announced by then
SELECT * FROM as_of_prices('PTT', DATE '2015-01-01', DATE '2020-06-30', DATE '2020-06-30');

-- Latest fundamentals known at a date (picks max knowledge_date <= as_of per period)
SELECT * FROM as_of_fundamentals(ARRAY['PTT'], ARRAY['net_income'], DATE '2020-06-30');
```

`as_of_*` are the only functions research code is permitted to call. An import-linter contract
plus a grep-based test forbid `SELECT ... FROM fact_` outside `data/store/`.
