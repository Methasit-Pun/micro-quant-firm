# G1 — IS/OOS splits, embargo, walk-forward

| | |
|---|---|
| **Version** | v1.0 |
| **Epic** | G — Validation |
| **Size** | L (3–5 days) |
| **Depends on** | E3, H1 |
| **Blocks** | G2, G3, G4 |

## Objective

The sample-splitting machinery: in-sample versus out-of-sample, an embargo between them, rolling
walk-forward analysis, and a held-out final period protected by ceremony.

## Why it matters

A single backtest over all history is one number with no error bar. Splits are what turn it into an
estimate with a confidence statement, and the held-out period is the only honest test the operator
gets — once.

## Interface

```python
# mqf/validation/splits.py
@dataclass(frozen=True)
class Split:
    name: str
    train: DateWindow
    test: DateWindow
    embargo_days: int

def simple_split(window: DateWindow, test_fraction: float, embargo_days: int) -> Split: ...
def walk_forward(window, train_months: int, test_months: int, step_months: int, embargo_days: int) -> list[Split]: ...
def anchored_walk_forward(window, initial_train_months: int, test_months: int, embargo_days: int) -> list[Split]: ...

# mqf/validation/runner.py
def run_split_backtests(spec: StrategySpec, splits: Sequence[Split], cfg) -> SplitResults: ...
def stitch_oos_curve(results: SplitResults) -> pl.DataFrame:
    """Concatenate out-of-sample segments into one continuous equity curve."""
```

## Detailed requirements

1. **Embargo between train and test** (default 21 trading days). Without it, a feature with a
   252-day lookback computed at the start of the test period uses data from the training period,
   which leaks. The embargo must be at least the maximum feature lookback in the spec — compute it
   from the spec rather than trusting the config, and warn when the configured value is too small.
2. **Walk-forward** in both rolling (fixed train length) and anchored (expanding train) forms. Each
   split produces its own run artifact, so any window can be inspected individually.
3. **Stitched OOS curve** is the headline result: the concatenation of only the out-of-sample
   segments. It is the closest thing available to a live track record, and it is what
   [G4](G4-strategy-registry-gate.md) evaluates. In-sample performance is context, never evidence.
4. **Held-out final period.** The most recent `holdout_months` (default 12) are excluded from every
   routine run. Using them requires `--use-holdout`, which:
   - increments `trials_used` in the registry ([G4](G4-strategy-registry-gate.md));
   - records the timestamp, the spec hash, and the reason in the research journal;
   - prints a warning stating how many times this strategy has now touched the holdout.
   The holdout is not locked away — that would be unenforceable on a single operator's own machine.
   It is made *visible and counted*, so a decision made on the fifth look is known to be a fifth
   look. That is the honest and achievable design.
5. **Parameter re-fitting inside walk-forward** (if the spec declares fitted parameters) uses only
   that split's training window. Re-fitting on the full sample and then walking forward is a leak
   that produces excellent and entirely fictitious results.
6. Splits are deterministic given the window and settings; no randomness in date selection.
7. Parallel execution of splits where the machine allows, with a deterministic result ordering.

## Acceptance criteria

- [ ] `simple_split` yields non-overlapping train/test with the embargo gap present
- [ ] An embargo shorter than the spec's max feature lookback produces a warning naming both values
- [ ] Walk-forward splits tile the window with no overlap between any test segments
- [ ] Stitched OOS curve is continuous and its length equals the sum of the test segments
- [ ] The holdout window is excluded from routine runs (assert no read touches it)
- [ ] `--use-holdout` increments the trial counter and writes a journal entry
- [ ] Re-fitted parameters in split *k* are computed only from split *k*'s training data
- [ ] Splits are reproducible across runs

## Tests

`tests/unit/validation/test_splits.py`: boundary arithmetic, embargo enforcement, tiling, holdout
exclusion (with a spy reader asserting no `as_of` inside the holdout), trial counting, and
re-fitting isolation.

## Traps

- **The embargo is the part most people skip**, and it is the part that matters most with long
  lookback features. A 252-day momentum feature at the first test date is mostly computed from
  training data.
- Walk-forward with too-short test windows produces many noisy estimates that look like a large
  sample but are not independent. Default to 12-month train / 3-month test and treat shorter test
  windows as suspicious.
- Reporting in-sample results next to out-of-sample results invites reading the better number.
  The tearsheet ([H2](H2-tearsheet-reporting.md)) must present the OOS curve first and label the
  in-sample one explicitly as non-evidence.

## Config touched

`config/base.yaml`: `validation.embargo_days`, `validation.holdout_months`,
`validation.walk_forward.*`.
