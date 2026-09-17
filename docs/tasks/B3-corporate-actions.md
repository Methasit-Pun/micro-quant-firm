# B3 — Corporate action ingest

| | |
|---|---|
| **Version** | v0.1 |
| **Epic** | B — Data intake |
| **Size** | M (1–2 days) |
| **Depends on** | A2, C1 |
| **Blocks** | C2 price adjustment, E5 ledger |

## Objective

Ingest dividends, splits, stock dividends, rights issues, and par changes as **events** with both
an announcement date and an ex-date, so adjustment can be computed point-in-time.

## Why it matters

Adjustment is derived from these rows ([C2](C2-asof-query-layer.md)); dividends are credited from
them ([E5](E5-ledger-and-accounting.md)). An incorrect or missing action produces a phantom price
jump that a momentum or reversal strategy will happily trade on.

## Detailed requirements

1. Populate `fact_corporate_action` per [DATA-MODEL.md §2.3](../DATA-MODEL.md).
2. **`knowledge_date = announce_date`, not `ex_date`.** A split is knowable when announced. Storing
   the ex-date as knowledge time creates a look-ahead window of weeks.
3. If `announce_date` is unavailable from the source, set a conservative default
   (`ex_date - 14 days` is **wrong** — it invents knowledge). Use `ex_date` itself, which is
   conservative in the safe direction, and flag `knowledge_date_estimated`.
4. Action types: `CASH_DIV`, `STOCK_DIV`, `SPLIT`, `REVERSE_SPLIT`, `RIGHTS`, `PAR_CHANGE`.
   Store `ratio_from`/`ratio_to` for ratio actions and `value` (THB/share) for cash dividends.
5. Thai specifics to handle explicitly:
   - **Interim and final dividends** in the same fiscal year — both are separate events.
   - **Stock dividends** are common on SET and adjust share count, not just price.
   - **Rights issues** at a discount to market: flag these; full rights adjustment is complex and
     may be deferred, but the affected window must be identifiable so a strategy is not silently
     trading a phantom gap.
   - **Par value changes** that mechanically restate share counts.
6. Idempotent on `(symbol, action_type, ex_date)`.
7. Cross-check: for every `CASH_DIV` and `SPLIT`, verify a price movement consistent with the
   action on the ex-date, within tolerance. Mismatches become quality issues in
   [C3](C3-data-quality-checks.md) rather than silent corrections.

## Acceptance criteria

- [ ] A known 2-for-1 split loads with correct ratio, announce date, and ex-date
- [ ] A stock dividend produces both a price factor and a share-count effect available to E5
- [ ] `knowledge_date` equals `announce_date` where known; estimated rows are flagged
- [ ] Re-ingesting the same window changes no rows
- [ ] Ex-date price cross-check flags a deliberately corrupted fixture

## Tests

`tests/golden/test_corporate_actions.py` with a fixture covering each action type, hand-computed
adjustment factors, and one deliberately inconsistent action that the cross-check must catch.

## Traps

- Cash dividends in Thailand carry a **10% withholding tax** for individuals. The action stores the
  gross amount; the tax is applied by the ledger ([E5](E5-ledger-and-accounting.md)) so the gross
  figure stays comparable to published data. PRD Q5.
- Rights issues are the most frequently mishandled action. If full support is deferred, make the
  deferral explicit in the data and visible on the tearsheet, not a silent approximation.

## Config touched

`config/sources.yaml`: `corporate_actions.*`. `config/base.yaml`: `tax.dividend_withholding_rate`.
