# Data Limitations

This document records known gaps and biases in the data that the system
ingests. All research consumers must read and acknowledge these limitations
before drawing conclusions from backtest results.

---

## 1. Survivorship Bias (B2 — Critical)

**Severity**: Critical for any backtest that selects from the full stock
universe.

### What is missing

Free data sources — including yfinance, the primary price source — do not
provide a comprehensive list of SET-listed companies that have since been
delisted. The following categories of companies are absent from the default
security master:

- Companies delisted due to bankruptcy, forced delisting, or merger/acquisition
  that occurred before the operator ran the initial ingest.
- Companies whose ticker was reallocated after delisting (symbol reuse — see
  §3 below).
- Companies listed on MAI (Market for Alternative Investment) that never
  appeared in the operator's seed symbol list.

### Impact on backtest results

Any backtest that constructs its universe from `dim_security` (the security
master) will systematically exclude companies that went to zero or were
involuntarily delisted. This creates a **survivorship bias** that inflates
returns, Sharpe ratios, and other performance metrics. The magnitude of the
bias increases with:

- Longer backtest windows (more delisting events are missed).
- Strategies that select from the full SET universe (vs. large-cap indices
  where constituents are more stable).
- Strategies that screen for low-price or financially distressed stocks.

### Bootstrap fallback (Dev 2, real-data population)

Until a real security master CSV exists, `ingest_security_master` (and
therefore `mqf data refresh`) does not simply do nothing: when
`config/ingest.yaml` → `security_master_primary: yfinance` (the default) and
no CSV is found under `data/raw/csv_import/security_master/`, it falls back
to `src/mqf/data/fixtures/yfinance_bootstrap_symbols.yaml` — a fixed list of
~50 currently-listed, liquid SET large/mid-cap symbols — and populates
`dim_security` from yfinance `Ticker.info` metadata (source =
`yfinance_bootstrap`). This is what `mqf data refresh --full` actually ran
against to populate `data/mqf.duckdb` with real prices (2015-01-01 to
present), corporate actions, and the trading calendar for ~50 real symbols.

This bootstrap is explicitly **not** a security master: `listing_date` and
`delisting_date` are always `NULL` (yfinance doesn't provide them), it
carries no delisted names, and it is a snapshot of today's liquid names, not
a point-in-time list. The `B2_DELISTED_COVERAGE` warning still fires against
it. Replace it with a real CSV as soon as one is available — see mitigation
1 below.

### Mitigation

1. **Obtain a comprehensive delisted-name list** from the SET SMART portal
   (requires a subscription). Import it into `dim_security` using the
   `ingest_security_master` function with a supplemental CSV.
2. **Restrict the backtest universe** to index constituents for which a
   verified constituent history is available (e.g., SET50 or SET100). **This
   is the adopted policy (PRD Q2)** — `fact_index_membership`,
   `AsOfReader.index_membership()`, `ingest_index_membership` (B8), and
   `UniverseConfig.index_member` (enforced as a `NOT_INDEX_MEMBER` rejection
   in `mqf.universe.builder`) all exist for this. What is still missing is
   the data itself: no automated source provides real SET50/SET100
   constituent history, so the operator must build a CSV (index_name,
   symbol, effective_from, effective_to) from SET's published rebalancing
   announcements and place it in `data/raw/csv_import/index_membership/`
   before any preset can safely set `index_member` — until then, setting it
   excludes every symbol rather than silently doing nothing.
3. **Document the universe construction method** in every strategy spec and
   result report.

### System behaviour

When `dim_security` has no rows with `delisting_date IS NOT NULL`, the ingest
logs:

```
WARNING  security_master_no_delisted_names
```

and inserts a standing quality warning in `meta_quality_issue` with
`check_id = 'B2_DELISTED_COVERAGE'`. Any report generated while this warning
is active must carry the survivorship-bias disclaimer.

---

## 2. Corporate Action Coverage (B3)

**Severity**: Medium for dividend-adjusted strategies; Low for price-momentum
strategies.

### What is missing

The yfinance adapter provides only two corporate action types:

| Available | Not available from free sources |
|-----------|--------------------------------|
| `CASH_DIV` | `STOCK_DIV` (stock dividend) |
| `SPLIT` / `REVERSE_SPLIT` | `RIGHTS` (rights offering) |
| | `PAR_CHANGE` (par value change) |

Rights offerings can represent significant dilution and are common for
distressed SET companies. Missing rights events will cause price-adjustment
factors to be incorrect for affected tickers after the ex-date.

### Mitigation

Supplement the yfinance ingest with a CSV file containing manually curated
rights, stock dividends, and par-change records. Pass the CSV path to
`ingest_corporate_actions(supplemental_csv=...)`.

### Announce date availability

yfinance does not return the **announce date** for corporate actions. When
`announce_date` is NULL, the system sets `knowledge_date = ex_date` and
`knowledge_date_estimated = TRUE`. Any research that requires strict
point-in-time knowledge of dividends before ex-date cannot use these rows
without additional verification.

---

## 3. Symbol Reuse (B2 — Medium)

**Severity**: Medium. Affects specific tickers; wrong exposure attribution.

The SET occasionally reallocates a ticker symbol after a company is delisted.
For example, ticker `XYZ` might refer to Company A before 2018 and Company B
after 2020 (two entirely different businesses).

The `ingest_security_master` function logs:

```
WARNING  symbol_reuse_detected  symbol=XYZ
```

when it detects a ticker that appears as both active and delisted in the
master. The operator must resolve this manually by:

1. Verifying the two listing windows refer to different companies.
2. Assigning a stable `security_id` by appending the listing date to the
   symbol (e.g., `XYZ_20050101` and `XYZ_20200601`).

Until resolved, price and corporate-action data for the symbol will be
attributed to a single entity, which is incorrect.

---

## 4. Investor Flow Coverage (B4)

**Severity**: Low for strategies that do not use flow signals.

SET investor-type flow data (foreign/institution/retail buy-sell values)
must be downloaded manually from the SET website. The system has no
automated pipeline for this data. Gaps in the flow history are not detected
automatically.

---

## 5. Calendar Coverage (B5)

**Severity**: Low. Affects date arithmetic only.

The SET holiday fixture (`src/mqf/market/fixtures/set_holidays.yaml`)
covers years **2015–2027**. Backtests or live schedules outside this range
will fall back to assuming all weekdays are trading days, which may be
incorrect for public holidays.

Update the fixture by adding entries for future years as the SET publishes
its annual holiday schedule (typically in November for the following year).

---

## 6. yfinance Terms of Use

yfinance retrieves data from Yahoo Finance APIs. Yahoo Finance data is
**for personal, non-commercial use only** and must not be redistributed.
Do not use this system to redistribute price data to third parties. See
[Yahoo Terms of Service](https://policies.yahoo.com/us/en/yahoo/terms/).

The operator must confirm compliance before enabling the yfinance adapter
(`enabled: true` in `config/sources.yaml`).
