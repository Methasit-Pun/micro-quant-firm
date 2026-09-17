# v1.1 — Research depth (B6–B8, D5–D7)

| | |
|---|---|
| **Version** | v1.1 |
| **Epics** | B (data), D (features) |
| **Total size** | ~2 weeks |
| **Depends on** | v1.0 complete |

Six tasks that broaden what the research platform can see. v1.0 proved the machinery; this feeds
it. Requirements V11-01 through V11-08 in [VERSIONS.md](../VERSIONS.md).

---

## B6 — Fundamentals ingest · L

**Objective.** Quarterly and annual financials into `fact_fundamental`
([DATA-MODEL.md §2.5](../DATA-MODEL.md)), with correct knowledge dates and restatement rows.

**Requirements.**
1. Long format: `(symbol, period_end, period_type, metric, value, restatement_seq)`.
2. Minimum metric set: revenue, net income, total assets, total liabilities, equity, receivables,
   inventory, operating cash flow, EPS, shares outstanding, dividends paid.
3. **`knowledge_date` is the filing publication date.** Where unavailable, apply the documented
   conservative lag (45 days after quarter end, 60 after year end) and set
   `knowledge_date_estimated = true`. Every backtest using estimated rows is weaker, and
   [C3](C3-data-quality-checks.md) reports the count.
4. Restatements insert new rows with an incremented `restatement_seq`; nothing is updated in place.
5. Reconcile: quarterly figures should sum toward the annual figure within tolerance; flag
   divergences as quality issues rather than adjusting.

**Acceptance.** A known restated company shows both versions; a backtest between the two dates sees
only the original. Estimated knowledge dates are counted and reported.

**Traps.** Thai filings are often Thai-language PDFs; structured data may need a paid source or
careful parsing — budget accordingly and prefer a source that publishes the filing timestamp,
because an estimated knowledge date undermines every fundamental strategy built on it.

---

## B7 — Announcement ingest · M

**Objective.** SET announcement metadata into `fact_announcement`, with raw text to the lake.

**Requirements.**
1. Metadata: id, symbol, `published_at`, category, Thai and English titles, URL.
2. Raw text (or PDF text extraction) stored at `data/raw/announcements/text/<id>.txt`; the store
   holds the path only.
3. `knowledge_date = date(published_at)`. Timestamps matter: an announcement published after the
   close is not actionable that day, so the backtest applies the same t+1 lag as any other signal.
4. Category taxonomy preserved as published, with a normalised `category_group` for filtering
   (financials, governance, corporate action, management change, other).
5. Respect the source rate limits and record terms of use in the adapter docstring.

**Acceptance.** Announcements for a known governance event are retrievable with correct timestamps;
raw text is on disk and re-parseable without refetching.

**Traps.** Thai text requires UTF-8 discipline end to end — file encoding, DuckDB storage, and
console output. Fix this at ingest, not at analysis time.

---

## B8 — Index membership, short-sale and program-trade data · M

**Objective.** `fact_index_membership` (SET50/SET100 history) plus post-2023 short-sale and
program-trade publications for regime context.

**Requirements.**
1. Membership with `effective_from`/`effective_to` and the announcement date as `knowledge_date` —
   a rebalance is known before it takes effect, and that gap is itself a tradeable event.
2. Enables `index_member` filtering in [C4](C4-universe-builder.md) and index-rebalance event
   studies.
3. Short-sale and program-trade series, market level and per symbol where published, used as
   regime features and as context for [G3](G3-robustness-suite.md) segmentation.

**Acceptance.** A known SET50 rebalance appears with correct effective and announcement dates;
universe filtering by index membership is point-in-time correct.

**Traps.** Using current index membership for historical universes is a severe survivorship-style
bias — today's SET100 is a list of companies that succeeded.

---

## D5 — Fundamental feature library · M

**Objective.** Point-in-time value and quality features.

**Features.** `pe_ttm`, `pb`, `ev_ebitda`, `roe`, `roa`, `gross_margin`, `net_margin`,
`debt_to_equity`, `current_ratio`, `accruals`, `asset_growth`, `earnings_growth_yoy`,
`dividend_yield`, `fcf_yield`.

**Requirements.**
1. Every feature reads through `as_of` and therefore uses the fundamentals known at that date,
   including the estimated-knowledge-date caveat.
2. TTM computations must handle missing quarters explicitly — never interpolate a missing quarter
   into existence.
3. Ratios combining a price (daily) with a fundamental (quarterly) use the latest known
   fundamental, and must not forward-fill beyond a configurable staleness limit (default 400 days).
   Beyond it, the value is null; a two-year-old book value is not a valuation input.
4. Sector-relative variants (feature minus sector median on that date) for cross-sectional use.

**Acceptance.** Leakage harness passes; a company that stopped filing produces nulls after the
staleness limit rather than a stale ratio.

**Traps.** Negative earnings make P/E meaningless; define the policy (null, or use earnings yield
instead — recommendation: earnings yield, which handles the sign naturally) and apply it
consistently.

---

## D6 — Rule-based governance red-flag screen · M

**Objective.** A per-symbol flag set identifying governance risk from structured data and keyword
rules — **no LLM** (that is [L2](L-llm-layer.md) in v3.1, and this is its baseline).

**Rules.**

| Flag | Rule |
|---|---|
| `AUDITOR_CHANGE` | Auditor differs from the prior year |
| `AUDITOR_QUALIFIED` | Qualified or disclaimed opinion keyword hit |
| `RECEIVABLES_SPIKE` | Receivables growth exceeds revenue growth by a threshold for 2+ quarters |
| `INVENTORY_SPIKE` | Same shape for inventory |
| `ACCRUALS_HIGH` | Accruals in the top decile cross-sectionally |
| `CFO_NI_DIVERGENCE` | Operating cash flow persistently below net income |
| `RELATED_PARTY` | Related-party keyword hits in announcements above a baseline rate |
| `LATE_FILING` | Filing later than the regulatory deadline |
| `CFO_DEPARTURE` | CFO or auditor resignation announcement |
| `DEBT_SPIKE` | Rapid leverage increase |
| `TRADING_ALERT` | SET trading alert, C-sign, or SP flag |

**Requirements.**
1. Output a per-(symbol, date) flag set plus a count, usable as a universe exclusion or a
   score penalty in any spec.
2. Every flag is point-in-time: computed only from data with `knowledge_date <= t`.
3. Each flag's threshold is a parameter and is part of `param_grid` robustness testing.
4. **This screen is negative-alpha avoidance**, per [PRD §6](../PRD.md). Evaluate it as such: the
   right metric is how much catastrophic loss it avoids, not how much return it adds.

**Acceptance.** The screen flags STARK Corp **before** its collapse using only prior-knowledge
data. If it cannot, report that plainly rather than tuning thresholds until it does — a screen
fitted to one known fraud predicts nothing about the next one. Also report the false-positive rate:
a screen that flags a third of the market is not usable.

**Traps.** With very few true fraud cases in SET history, this is a severely imbalanced problem.
Statistical validation is weak by construction, so favour rules with a clear economic rationale
over rules that fit the handful of known cases.

---

## D7 — Event-study utility · M

**Objective.** Measure cumulative abnormal return around dated events, with significance.

**Requirements.**
1. `event_study(events, window=(-10, +20), model="market_adjusted")` returning per-event and
   aggregate CAR with t-statistics.
2. Benchmark models: market-adjusted (return minus SET), and market model (beta-adjusted, with beta
   estimated on a pre-event window that excludes the event).
3. Handle overlapping events, thin trading, and events on non-trading days.
4. Supports the calendar-event thesis in [PRD §6](../PRD.md): dividends, index rebalances, earnings
   dates, governance announcements.

**Acceptance.** Reproduces a known dividend ex-date drop within tolerance; t-statistics match a
hand-computed example.

**Traps.** Event studies on thin names produce large apparent abnormal returns that are mostly
bid-ask bounce. Apply the liquidity filter from [C4](C4-universe-builder.md) before concluding
anything.
