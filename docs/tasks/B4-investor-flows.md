# B4 — Investor-type flow ingest

| | |
|---|---|
| **Version** | v0.1 |
| **Epic** | B — Data intake |
| **Size** | M (1–2 days) |
| **Depends on** | A2, C1 |
| **Blocks** | D3 flow features |

## Objective

Ingest SET daily trading value broken down by investor type: foreign, local institution,
proprietary (broker), and local retail — buy value, sell value, and net.

## Why it matters

This is the most distinctly SET-specific dataset in the project and the basis of the primary alpha
thesis in [PRD §6](../PRD.md): the exchange publishes the flow breakdown daily, it is public, and
it is under-exploited by retail participants. Persistent foreign net-selling regimes have driven
multi-month index moves.

## Detailed requirements

1. Populate `fact_investor_flow` per [DATA-MODEL.md §2.4](../DATA-MODEL.md), one row per
   `(trade_date, investor_type, market)`.
2. Investor types normalised to `FOREIGN`, `INSTITUTION`, `PROPRIETARY`, `LOCAL_RETAIL`.
   Keep the source label in a `source_label` column so a source-side renaming is detectable.
3. `market` distinguishes `SET` and `mai` where the source separates them.
4. `knowledge_date = trade_date` — SET publishes after the close.
5. **Integrity check on load:** the four investor types' buy values must sum to the market total
   buy value, and the same for sell, within a rounding tolerance. Net must equal buy minus sell.
   A failure is a quality error, never an auto-correction.
6. Backfill the full history window; flows are a small dataset, so a full refetch is cheap and is
   the preferred repair path.
7. Units: store THB (not millions). Sources publish in millions; convert on load and assert
   magnitude in a test, because a 10^6 error here is invisible in a z-score and fatal in sizing.

## Acceptance criteria

- [ ] Full history loads with all four investor types present per trading day
- [ ] Buy/sell totals reconcile across investor types within tolerance
- [ ] A day where the source publishes no data produces no row (not a zero row) and is flagged
- [ ] Units test: a known day matches the published figure in THB
- [ ] Re-ingest is idempotent

## Tests

`tests/unit/ingest/test_flows.py`: normalisation mapping, unit conversion, reconciliation check,
missing-day handling, idempotency.

## Traps

- **Market-level only.** SET publishes the investor-type breakdown at market level, not per
  symbol. Any per-symbol flow feature is therefore an inference, not data; if a per-symbol source
  is ever added, it belongs in a separate table with its own provenance.
- Half-session days and special sessions produce unusual totals. Do not treat a low-total day as
  missing data; check `dim_trading_calendar` ([B5](B5-trading-calendar.md)).
- The publication schedule has changed historically. Verify that early history has the same four
  categories; if a category was introduced later, record the start date in
  `docs/DATA-LIMITATIONS.md` so features do not compute a z-score across a definitional break.

## Config touched

`config/sources.yaml`: `flows.*`.
