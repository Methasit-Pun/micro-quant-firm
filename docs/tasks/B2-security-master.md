# B2 — Security master including delisted names

| | |
|---|---|
| **Version** | v0.1 |
| **Epic** | B — Data intake |
| **Size** | M (1–2 days) |
| **Depends on** | A2, C1 |
| **Blocks** | C4 universe, G3 survivorship test |

## Objective

Maintain `dim_security`: identity, sector, board, listing date, and — critically —
**delisting date and reason** for names that no longer exist.

## Why it matters

Survivorship bias is the single largest source of false optimism in a retail backtest. If the
universe only contains names that exist today, every backtest silently excludes the companies that
went to zero — exactly the outcome the risk rules exist to survive. This task is what makes the
survivorship delta in [G3](G3-robustness-suite.md) measurable instead of hypothetical.

## Scope

**In:** security master ingest, versioned by `knowledge_date`, including dead names and sector
history.
**Out:** index membership (v1.1, [V11](V11-research-depth.md)), fundamentals.

## Detailed requirements

1. Ingest into `dim_security` per [DATA-MODEL.md §2.1](../DATA-MODEL.md), versioned: a sector
   reclassification inserts a new row with a new `knowledge_date` rather than updating.
2. **`delisting_date` and `delisting_reason` must be populated** for names no longer listed.
   Reasons: `VOLUNTARY`, `MERGER`, `REGULATORY`, `BANKRUPTCY`, `UNKNOWN`.
3. Sources, in order of preference: SET listed-securities file, SET delisting announcements,
   broker instrument master. Record which source supplied each row.
4. **If a complete delisted history cannot be obtained**, do not silently proceed. Write the
   limitation into `docs/DATA-LIMITATIONS.md` with the date, and make
   [C3](C3-data-quality-checks.md) emit a standing warning. Every backtest result then carries a
   known upward bias, and the operator must see that on the tearsheet — see
   [ROADMAP.md §5](../ROADMAP.md), week 2 decision point.
5. Detect and flag **symbol reuse**: the same ticker with two disjoint listing windows. Assign a
   stable internal `security_id` so downstream joins do not merge two different companies.
6. Reconcile against `fact_price_eod`: every symbol with prices must exist in the master, and any
   symbol with prices after its `delisting_date` is a quality error.
7. Sector and industry use SET classifications, stored as given. Do not remap to GICS.

## Acceptance criteria

- [ ] `dim_security` contains at least one name with a populated `delisting_date`
- [ ] `security_master(as_of=2018-06-01)` includes a company delisted in 2019
- [ ] A sector reclassification produces two rows, and `as_of` returns the correct one per date
- [ ] Symbol reuse is detected and produces distinct `security_id` values
- [ ] Every symbol in `fact_price_eod` exists in `dim_security` (reconciliation test)
- [ ] If delisted coverage is incomplete, `mqf data verify` reports it as a standing warning

## Tests

`tests/unit/ingest/test_security_master.py`: versioning, as-of resolution, delisted inclusion,
symbol reuse detection, price reconciliation.

## Traps

- Free data sources almost never include delisted names. Budget time for this; it may require
  scraping SET delisting announcements, or accepting and **documenting** the gap.
- A name can be suspended (SP) for months and then relist. Suspension is not delisting; conflating
  them removes tradeable history.
- Thai companies restructure and rename relatively often. Name changes are not new securities.

## Config touched

`config/sources.yaml`: `securities.*`.
