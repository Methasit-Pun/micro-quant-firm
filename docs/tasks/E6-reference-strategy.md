# E6 — Reference strategies as regression fixtures

| | |
|---|---|
| **Version** | v0.2 |
| **Epic** | E — Market and engine |
| **Size** | S (half a day) |
| **Depends on** | E3, D2, D4 |
| **Blocks** | G4 acceptance |

## Objective

Three fixed strategy specs used as regression fixtures and as the acceptance evidence for the
validation gate: one trivially correct, one plausible, one deliberately overfit.

## Why it matters

Without fixed reference strategies there is nothing to regress against — every engine change would
need a human to judge whether the new numbers are better or just different. The overfit reference
is also how [G4](G4-strategy-registry-gate.md) proves the gate can say no, which is the single most
important acceptance criterion in v1.0.

## The three specs

### 1. `specs/reference/buy_hold_set50.yaml` — correctness fixture

Equal-weight the SET50 constituents, rebalance monthly, hold forever otherwise. Its purpose is to
be verifiable by hand: its return should approximate an equal-weighted SET50 index minus costs. If
it does not, the engine is wrong, not the strategy.

**Acceptance:** annual return tracks a hand-computed equal-weight benchmark within the modelled
cost drag, and the discrepancy is explainable.

### 2. `specs/reference/reversal_midcap.yaml` — plausible fixture

The mean-reversion hypothesis from [PRD §6](../PRD.md): short-horizon reversal on liquid mid-caps,
weekly rebalance, 10 positions, 21-day holding, 20% stop. Its purpose is to exercise the full
pipeline — features, sizing, lot rounding, stops, costs — with realistic turnover.

**Acceptance:** runs end to end; blotter shows realistic lot counts and cost drag; used as the
performance benchmark for the 60-second runtime target.

### 3. `specs/reference/overfit_trap.yaml` — the gate's test subject

A deliberately data-mined strategy with no economic rationale: parameters chosen by searching the
full sample for the best combination (for example, entry on specific weekdays, a lookback tuned to
the exact best value, a filter threshold fitted to the sample). Its `hypothesis` field states
plainly that it is a data-mining artifact, so nobody mistakes it for a candidate.

**Acceptance:** it produces an attractive in-sample equity curve **and** is rejected by
[G4](G4-strategy-registry-gate.md) with named failing checks. If the gate passes it, the gate is
not finished.

## Detailed requirements

1. Specs live in `specs/reference/` and are version-controlled — unlike research specs, which the
   operator may keep locally.
2. A regression test runs all three against a **fixed, committed fixture dataset** (a small
   synthetic or heavily trimmed real panel, small enough to commit) and asserts metrics match
   stored expected values within a tight tolerance. Any engine change that moves the numbers must
   either be a deliberate fix (update the expectations in the same commit, with a reason in the
   message) or a bug.
3. The fixture dataset must include a split, a dividend, a halt, a delisting, and a thin name, so
   the regression exercises the awkward paths rather than only the easy ones.
4. `mqf backtest run --spec specs/reference/reversal_midcap.yaml` is the documented smoke test in
   the README.

## Acceptance criteria

- [ ] All three specs load, validate, and run
- [ ] Regression test asserts stored metrics for all three on the fixture dataset
- [ ] The fixture dataset contains all five awkward cases listed above
- [ ] Buy-and-hold reference reconciles to a hand-computed benchmark
- [ ] Overfit reference produces a strong in-sample curve (so the trap is convincing)
- [ ] Changing a cost constant changes the regression numbers and fails the test loudly

## Traps

- Do not commit real market data if the source terms forbid redistribution. A synthetic panel with
  realistic properties is acceptable and is often better, because the awkward cases can be
  constructed deliberately rather than hunted for.
- The overfit reference must be genuinely attractive in-sample. A weak trap tests nothing — if the
  gate would reject it on raw performance alone, it is not testing the overfitting checks.
