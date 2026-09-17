# G2 — Deflated Sharpe, PBO, and the trial counter

| | |
|---|---|
| **Version** | v1.0 |
| **Epic** | G — Validation |
| **Size** | L (3–5 days) |
| **Depends on** | G1, H1 |
| **Blocks** | G4 |

## Objective

Quantify how much of an apparent edge is explained by the number of things tried: a persistent
trial counter, the deflated Sharpe ratio, and the probability of backtest overfitting via
combinatorially symmetric cross-validation.

## Why it matters

[PRD §2 problem 3](../PRD.md): one person testing many ideas on one small market will find spurious
edges. A Sharpe of 1.2 found on the first try and a Sharpe of 1.2 found on the fortieth are
completely different pieces of evidence, and nothing except bookkeeping can tell them apart after
the fact.

## Interface

```python
# mqf/validation/overfit.py
def deflated_sharpe_ratio(
    observed_sharpe: float, n_trials: int, n_observations: int,
    skew: float, kurtosis: float, variance_of_trial_sharpes: float,
) -> DSRResult:
    """Bailey & Lopez de Prado. Returns the deflated SR and the probability it exceeds zero."""

def probability_of_backtest_overfitting(
    performance_matrix: np.ndarray, n_splits: int = 16,
) -> PBOResult:
    """CSCV: the fraction of splits where the in-sample best configuration underperforms
    the median out-of-sample."""

def minimum_track_record_length(sharpe: float, skew: float, kurtosis: float, target: float = 0.0) -> float:
    """How long a track record must be before this Sharpe is distinguishable from the target."""

# mqf/validation/trials.py
class TrialCounter:
    def record(self, theme: str, spec_hash: str, note: str) -> int: ...
    def count(self, theme: str) -> int: ...
```

## Detailed requirements

1. **Trial counter, persisted across sessions** in `meta_strategy_registry` and a plain-text
   research journal. It counts by *theme* (for example `mean_reversion`, `foreign_flow`), not by
   spec hash, because twelve variants of one idea are twelve trials of that idea, not twelve
   independent discoveries. The theme is declared in the spec.
2. Counting is **automatic**: every gauntlet run increments its theme's counter. There is no manual
   entry point, because a counter that depends on remembering to increment it will not be
   incremented on the run that matters.
3. **Deflated Sharpe ratio** per Bailey and Lopez de Prado, accounting for the number of trials,
   sample length, and the non-normality of returns (skew and kurtosis both matter, and both are
   substantial for a concentrated long-only book). Report the deflated value alongside the raw one
   everywhere the raw one appears.
4. **PBO via CSCV:** split the OOS return series into `n_splits` combinations, find the
   in-sample-best parameter configuration in each, and measure how often it lands below the median
   out-of-sample. A PBO above 0.5 means the selection procedure is worse than random, and that is a
   gate failure regardless of how good the headline numbers look.
5. **Minimum track record length** is reported for every candidate. For a strategy rebalanced
   weekly with a Sharpe near 1, this number is often several years, and seeing it stated plainly is
   the most effective antidote to over-confidence the system can offer.
6. **Effective sample size** adjustment: for a market-level signal (see
   [D3](D3-flow-features.md)), the number of independent observations is far smaller than the
   number of symbol-days. Compute and report effective N based on the signal's autocorrelation, and
   use it — not the raw row count — in every statistic here.
7. All statistics are computed on the **stitched out-of-sample** curve from
   [G1](G1-validation-splits.md), never on in-sample results.
8. Every function carries a docstring citing its source and stating its assumptions, since these
   are the numbers the gate will use to refuse a strategy and the operator will want to argue with.

## Acceptance criteria

- [ ] Deflated Sharpe reproduces published worked examples within tolerance
- [ ] Raising `n_trials` from 1 to 50 with everything else fixed lowers the deflated Sharpe
      materially (regression test with exact expected values)
- [ ] PBO on a deliberately overfit input exceeds 0.5; PBO on a genuine signal fixture is low
- [ ] Trial counter persists across process restarts and increments automatically per gauntlet run
- [ ] Counter aggregates by theme, not by spec hash
- [ ] Minimum track record length is reported for every candidate
- [ ] Effective sample size is used in place of raw N for a market-level signal fixture

## Tests

`tests/unit/validation/test_overfit.py`: published worked examples for DSR, synthetic overfit and
genuine-signal fixtures for PBO, counter persistence across restarts, and effective-N computation
against a fixture with known autocorrelation.

## Traps

- These statistics are easy to compute and easy to misapply. Each function must state its
  assumptions in its docstring, and the gate report must show inputs alongside outputs so the
  numbers can be checked rather than believed.
- The trial counter will eventually produce an uncomfortable number. That discomfort is the
  feature. Resetting it because "those earlier trials were just exploration" defeats the entire
  mechanism — if a reset path is ever added, it must write a journal entry and be visible in the
  gate report forever.
- Non-normality matters more here than in a diversified book: 10 concentrated long-only positions
  in Thai mid-caps produce fat tails and negative skew, which inflate a naive Sharpe.

## Config touched

`config/base.yaml`: `validation.pbo_splits`, `validation.dsr_benchmark_sharpe`.
