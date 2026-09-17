# E3 — Backtest event loop and run artifacts

| | |
|---|---|
| **Version** | v0.2 |
| **Epic** | E — Market and engine |
| **Size** | L (3–5 days) |
| **Depends on** | D4, F2, E4, E5, C4 |
| **Blocks** | E6, G1–G4, H1–H3 |

## Objective

The daily event loop that takes a `StrategySpec` and a date window and produces an immutable,
reproducible run artifact.

## Why it matters

This is where every other component meets. Its correctness is mostly about *sequencing*: what is
known when, and what may be acted on when. A single off-by-one in the loop turns a mediocre
strategy into a spectacular one, and there is no alert for that.

## The loop

For each trading day `t` in the window:

```
1. Mark to market       : value yesterday's positions at t's prices (via E5)
2. Apply corporate actions for ex_date == t (dividends, splits) (E5)
3. Execute pending orders from t-1, at t's open (E4)      ← execution happens BEFORE signal
4. Check stops and the drawdown kill-switch (F1)
5. Build universe as_of t (C4)
6. Compute features as_of t, using data through t (D1)
7. Generate signal and target weights from the spec (D4)
8. Construct orders (F2) → risk engine (F1)
9. Queue orders for execution at t+1
10. Snapshot portfolio state and append to the equity curve
```

Step 3 before step 6 is the essential discipline: today's orders were decided with yesterday's
information.

## Interface

```python
# mqf/backtest/engine.py
def run_backtest(
    spec: StrategySpec,
    window: DateWindow,
    cfg: BacktestConfig,
    reader: AsOfReader,
) -> RunArtifact: ...

@dataclass(frozen=True)
class BacktestConfig:
    initial_capital: Decimal = Decimal("50000")
    execution_timing: Literal["next_open", "next_close"] = "next_open"
    signal_lag_days: int = 1
    seed: int = 42
```

## Detailed requirements

1. **`as_of = t` on every read.** The reader is constructed per date, or `as_of` is threaded to
   every call; there is no "load everything once, slice later" shortcut, because that shortcut is
   how the whole point-in-time apparatus gets bypassed for speed.
2. **Execution lag is enforced structurally**, not by convention: orders generated on `t` enter a
   pending queue and can only be consumed on a later date. Attempting to fill an order on its own
   signal date raises.
3. **Run artifact** written to `runs/<run_id>/`, containing:
   - `config.json` — full resolved config plus `config_hash`
   - `spec.yaml` — the canonical spec plus `spec_hash`
   - `snapshot.json` — `data_snapshot_hash` and per-table stats
   - `equity_curve.parquet` — date, cash, positions value, NAV, drawdown, gross exposure
   - `blotter.parquet` — every order: proposed qty, approved qty, binding rules, fill qty, fill
     price, each cost component, and the reason if unfilled
   - `positions.parquet` — daily holdings with cost basis and unrealised P&L
   - `metrics.json` — from [H1](H1-metrics-library.md)
   - `environment.json` — package versions, Python version, platform, git commit
   `run_id` is derived from `(spec_hash, config_hash, snapshot_hash, window)` so an identical run
   is identifiable as such rather than producing a second artifact.
4. **Determinism.** Seed everything; no set iteration order, no dict ordering dependence, no
   wall-clock in any calculation. Two runs must produce byte-identical `metrics.json`. Add a CI
   test that runs the reference strategy twice and diffs.
5. **Warm-up.** The loop begins accumulating state before the window start so the first traded day
   has fully warmed features; no trades occur during warm-up.
6. Progress reporting for long runs, to stderr, suppressed under `--quiet`.
7. **Performance:** 10 years × 300 names in under 60 s ([PRD NFR3](../PRD.md)). Achieve it by
   computing features in a vectorised panel pass per rebalance date rather than per symbol per day.
8. **Fail loudly.** An unexpected state (negative cash, negative position, NAV mismatch, unknown
   symbol) raises and aborts the run. A backtest that silently repairs itself produces numbers
   nobody should trust.

## Acceptance criteria

- [ ] Reference strategy runs end to end and writes every artifact file
- [ ] Two identical runs produce identical `metrics.json` and the same `run_id`
- [ ] An order cannot be filled on its signal date (raises)
- [ ] Changing `signal_lag_days` from 1 to 0 is rejected by config validation with an explanation
- [ ] NAV reconciles daily: `cash + Σ(qty × close) == NAV` to 0.01 THB
- [ ] A forced negative cash scenario raises rather than continuing
- [ ] Performance target met on the reference run
- [ ] A run over a window containing a delisting handles the position exit correctly

## Tests

`tests/integration/test_backtest.py` (marked `slow`): full reference run, determinism, NAV
reconciliation, delisting mid-hold, halt mid-hold, and a stop trigger.
`tests/unit/backtest/test_loop_sequencing.py`: the ordering guarantees, with a spy reader that
records every `as_of` value requested and asserts none exceeds the current loop date — this single
test is the best protection against look-ahead in the loop.

## Traps

- The most damaging bug possible here is using `t`'s close to decide and fill on `t`'s close.
  The spy-reader test above exists specifically to catch it.
- **Delisting mid-hold** needs an explicit policy: exit at the last available price, with a
  configurable haircut for a regulatory delisting. Silently dropping the position from the
  portfolio inflates returns, and this is precisely the fraud-case scenario the risk rules exist
  for. Make the haircut visible on the tearsheet.
- Rebalance frequency interacts with the calendar: "weekly on Monday" must handle a Monday holiday
  by moving to the next trading day, and that rule must be the same in the backtest and in the
  v2.0 daily runner.

## Config touched

`config/base.yaml`: `backtest.initial_capital`, `backtest.execution_timing`,
`backtest.delisting_haircut_pct`, `backtest.seed`.
