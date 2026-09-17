# C2 — `as_of()` query layer and price adjustment

| | |
|---|---|
| **Version** | v0.1 |
| **Epic** | C — Store |
| **Size** | L (3–5 days) |
| **Depends on** | C1, B1, B3 |
| **Blocks** | C3, C4, D1, everything downstream |

## Objective

The single read path for all research code: point-in-time queries that cannot return data the
system could not have known, plus query-time price adjustment computed only from corporate actions
known as of the query date.

## Why it matters

This is the component that makes PRD goal G1 real. Every backtest number in the project is only
as trustworthy as this layer. It is also the easiest place in the system to introduce a subtle,
career-ending bug, which is why it gets its own leakage test suite.

## Scope

**In:** `AsOfReader` implementation, adjustment factor computation, SQL macros, the enforcement
mechanism that blocks non-`as_of` reads.
**Out:** feature computation (D1), universe rules (C4).

## Interface

Implements `AsOfReader` from [ARCHITECTURE.md §4.1](../ARCHITECTURE.md).

```python
# mqf/data/store/reader.py
class DuckDBAsOfReader(AsOfReader):
    def __init__(self, store_path: Path, read_only: bool = True) -> None: ...

    def prices(self, symbols, start, end, as_of, adjusted=True) -> pl.DataFrame: ...
    def fundamentals(self, symbols, metrics, as_of) -> pl.DataFrame: ...
    def investor_flows(self, start, end, as_of) -> pl.DataFrame: ...
    def announcements(self, symbols, start, end, as_of) -> pl.DataFrame: ...
    def security_master(self, as_of) -> pl.DataFrame: ...
    def trading_days(self, start, end) -> list[date]: ...
    def snapshot_hash(self) -> str: ...

# mqf/data/store/adjust.py
def adjustment_factors(conn, symbols, as_of: date) -> pl.DataFrame:
    """One row per (symbol, effective_from) with the cumulative factor."""
```

## Detailed requirements

1. **Every method takes `as_of` and filters `knowledge_date <= as_of`.** There is no optional
   bypass, no `include_future` flag, no default of `today`. Omitting `as_of` is a `TypeError`.
2. **Restatement resolution:** for `fundamentals`, return, per `(symbol, period_end, metric)`, the
   row with the greatest `knowledge_date <= as_of` (highest `restatement_seq` as a tiebreak).
3. **Adjustment factors** per [DATA-MODEL.md §2.3](../DATA-MODEL.md): the factor applied to a price
   at date `t` is the product of ratios for actions with `ex_date > t` **and**
   `knowledge_date <= as_of`. Cash dividends adjust only when `adjusted=True` and
   `dividend_adjusted=True` in config; splits always adjust. Volume is adjusted inversely.
4. Return polars DataFrames with a fixed, documented schema per method. Column names and dtypes
   are part of the contract; changing one requires updating dependent tasks.
5. `trading_days` reads `dim_trading_calendar`, never `SELECT DISTINCT trade_date FROM
   fact_price_eod` — a data gap and a holiday must remain distinguishable.
6. **Enforcement.** Two mechanisms, both in CI:
   - the import-linter contract from [A1](A1-repo-scaffold.md) (research packages cannot import
     `data.ingest` or `data.sources`);
   - a test that greps `src/mqf/{features,backtest,strategy,validation,universe}` for
     `fact_`, `FROM fact`, or direct `duckdb.connect` and fails on any hit.
7. Read-only connection by default. A research path must not be able to write.
8. Performance: a 10-year, 300-symbol adjusted price query returns in under 2 s. Cache adjustment
   factors per `(as_of, symbol set)` within a process.
9. Every method logs its row count and `as_of` at debug level — the first thing anyone checks when
   a backtest looks wrong.

## Acceptance criteria

- [ ] **Knowledge cutoff:** a fundamental row with `knowledge_date = 2021-05-15` is absent at
      `as_of(2021-05-14)` and present at `as_of(2021-05-15)`
- [ ] **Restatement:** a restated Q2 shows the original value between the two knowledge dates and
      the restated value after
- [ ] **Split adjustment:** a 2-for-1 split announced 2020-03-01, ex 2020-04-01 leaves prices
      before 2020-04-01 unadjusted at `as_of(2020-03-31)` and halved at `as_of(2020-04-02)`
- [ ] **Unannounced action:** the same split is invisible at `as_of(2020-02-28)`, so history is
      unadjusted — the correct behaviour, and the one most libraries get wrong
- [ ] **Delisted name:** a name delisted in 2019 returns prices for its live window at
      `as_of(2018-06-01)`
- [ ] **Enforcement:** adding `SELECT * FROM fact_price_eod` inside `features/` fails CI
- [ ] Calling `prices()` without `as_of` is a type error, caught by mypy

## Tests

`tests/unit/store/test_asof.py` and `tests/golden/test_adjustment.py` with a hand-built fixture
store containing: one split, one stock dividend, one cash dividend, one restatement, one delisted
name, and one symbol with a data gap. Hand-compute the expected adjusted series and assert to the
cent.

## Traps

- The most common bug is adjusting with **all** known actions rather than actions known
  `as_of`. That single mistake makes momentum backtests look excellent.
- Cash dividend adjustment is a modelling choice, not a fact. Make it configurable and record the
  setting in the run artifact; total-return and price-return backtests are different experiments.
- Thai stocks do rights issues and par changes more often than a US-centric assumption expects.
  Handle `RIGHTS` and `PAR_CHANGE` explicitly, even if the first implementation only logs a
  warning and excludes affected windows.

## Config touched

`config/base.yaml`: `store.dividend_adjusted` (default `true`), `store.adjust_volume`
(default `true`).
