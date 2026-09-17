# C3 — Data quality and reconciliation suite

| | |
|---|---|
| **Version** | v0.1 |
| **Epic** | C — Store |
| **Size** | M (1–2 days) |
| **Depends on** | C2 |
| **Blocks** | v0.1 sign-off |

## Objective

`mqf data verify`: a suite of checks that measures data quality rather than assuming it, writes
findings to `meta_quality_issue`, and produces a report the operator reads before trusting any
backtest.

## Why it matters

[PRD constraint C8](../PRD.md) says free Thai data is patchy and survivorship-biased. The response
is not to hope, it is to measure. Every backtest tearsheet should be readable next to a known
quality state of the data behind it.

## Checks to implement

| ID | Check | Severity | Notes |
|---|---|---|---|
| Q-001 | Price gaps: a trading day with no row for a listed, unsuspended symbol | error | Uses `dim_trading_calendar`, not observed dates |
| Q-002 | Zero or negative price, or high < low, or close outside [low, high] | error | Basic OHLC sanity |
| Q-003 | Extreme single-day move beyond the ±30% band without a corresponding corporate action or halt | warning | Usually a missed split |
| Q-004 | Duplicate primary keys in any table | error | DuckDB does not enforce all PKs |
| Q-005 | Symbol with prices after its `delisting_date` | error | Identity or ingest bug |
| Q-006 | Symbol in prices missing from `dim_security` | error | Reconciliation |
| Q-007 | Investor-flow totals not reconciling across types | error | See [B4](B4-investor-flows.md) |
| Q-008 | Rows with `knowledge_date_estimated = true`, counted by table | warning | The weakest link in any backtest using them |
| Q-009 | Stale symbol: no rows for N trading days while still listed | warning | Early delisting or suspension signal |
| Q-010 | Cross-source price disagreement beyond tolerance | warning | Only if a cross-check source is configured |
| Q-011 | Calendar vs observed trading days disagreement | warning | Calendar or ingest drift |
| Q-012 | Delisted-name coverage below expectation | warning | Standing survivorship warning from [B2](B2-security-master.md) |
| Q-013 | Corporate action with no matching ex-date price movement | warning | See [B3](B3-corporate-actions.md) |
| Q-014 | Volume zero on a non-halted trading day | warning | Illiquidity; feeds the universe filter |

## Detailed requirements

1. Each check is a class with `id`, `severity`, `description`, and `run(conn) -> list[Issue]`.
   Adding a check must not require touching a runner.
2. Findings persist to `meta_quality_issue` with `detected_at`, so quality over time is itself
   inspectable.
3. **Waivers:** `config/quality_waivers.yaml` entries require a check ID, a scope
   (symbol/date-range), a reason, and an `expires_on`. An expired waiver is a warning and stops
   suppressing. There is no permanent waiver.
4. `mqf data verify --fail-on-severity error` exits 3 on any unwaived error, so CI and the daily
   runner can gate on it.
5. Report output: Markdown summary plus a machine-readable JSON, written to
   `runs/quality/<timestamp>/`.
6. **Rebuild test** (integration, marked `slow`): drop the store, rebuild from
   `data/raw/`, and assert an identical `snapshot_hash`. This proves the lake is sufficient and
   the store is disposable.

## Acceptance criteria

- [ ] All 14 checks implemented, each with a unit test using a deliberately corrupted fixture
- [ ] `mqf data verify` produces both report formats and populates `meta_quality_issue`
- [ ] An unwaived error exits 3; a waived one exits 0 and is listed as waived
- [ ] An expired waiver stops suppressing and is reported
- [ ] Store rebuild from the lake reproduces the same snapshot hash
- [ ] Running verify on the real dataset produces a report the operator can act on

## Traps

- **Never auto-repair.** A check that silently fixes data destroys the evidence that the source is
  unreliable. Report, waive deliberately, or fix the ingest.
- Severity discipline matters: if everything is an error, verify gets ignored. Reserve `error` for
  conditions that make a backtest wrong, and `warning` for conditions that make it uncertain.

## Config touched

`config/quality_waivers.yaml`, `config/base.yaml`: `quality.stale_symbol_days`,
`quality.crosscheck_tolerance_bps`.
