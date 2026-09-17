# G3 — Robustness suite: parameters, costs, regimes, survivorship, randomisation

| | |
|---|---|
| **Version** | v1.0 |
| **Epic** | G — Validation |
| **Size** | L (3–5 days) |
| **Depends on** | G1, E3, B2 |
| **Blocks** | G4 |

## Objective

The battery of stress tests that distinguish a robust edge from a fitted curve: parameter surface,
cost stress, regime segmentation, survivorship delta, and randomisation baselines.

## Why it matters

A strategy can pass out-of-sample testing and still be fragile — working only at one parameter
value, only before a rule change, only at zero cost, or only on surviving companies. Each test here
targets one specific way [PRD §11](../PRD.md) says this project can fail.

## The five tests

### 1. Parameter robustness surface

Run the full `param_grid` from the spec ([D4](D4-strategy-spec.md)) and produce a performance
surface.

- **Knife-edge detection:** if the chosen parameter is a local maximum whose neighbours degrade by
  more than `knife_edge_threshold` (default 50% of the metric), fail. A real edge is a plateau; a
  fitted one is a spike.
- Report the surface as a table and a heatmap, plus the rank of the chosen parameter within its grid.
- **The chosen parameter should not be the single best one in the grid.** If it always is, the
  operator is fitting, and the report should say so directly.

### 2. Cost stress

Re-run at 1×, 1.5×, 2×, and 3× modelled costs from [E1](E1-cost-model.md).

- Gate requirement: positive net return and acceptable Sharpe at **2×**.
- Report the cost multiple at which expectancy crosses zero — the breakeven cost multiple. A
  strategy surviving only to 1.1× is one broker fee change away from dead.
- Also report cost as a fraction of gross return. Above roughly 50%, the strategy is mostly paying
  the broker, which at 50k THB is the single most likely failure mode.

### 3. Regime segmentation

Split results at configurable boundaries (default: the 2023–24 SET rule changes, per
[PRD C7](../PRD.md)), and report metrics per regime.

- Fail if the edge exists in only one regime **unless** the spec states a reason why the strategy
  should be regime-dependent. The gate reads that field; it does not accept its absence.
- Additional default boundaries worth segmenting: COVID (2020), and the 2023–24 foreign-outflow
  period.
- Report the per-regime sample size, because a regime with 40 trades supports no conclusion at all.

### 4. Survivorship delta

Run twice: once on the full point-in-time universe including delisted names
([B2](B2-security-master.md)), once on survivors only.

- Report the performance difference. This *quantifies* the bias a naive backtest would have had.
- If delisted coverage is incomplete, report the delta as a lower bound and mark the result
  `UNQUANTIFIED` — better an honest unknown than a comforting number.
- A strategy whose edge disappears when dead companies are included was picking up survivorship,
  not alpha.

### 5. Randomisation baselines

Three controls, each run `n_iterations` times (default 100):

- **Random entry:** same universe, same position count, same holding period, random selection. The
  strategy must beat this distribution at the configured percentile (default 95th).
- **Shuffled signal:** the signal values are permuted across symbols within each date, destroying
  the cross-sectional information while preserving the trading pattern and cost structure. This
  separates "the signal works" from "trading this much in this universe happens to work".
- **Buy-and-hold benchmark:** equal-weight universe, and the SET index. A long-only strategy that
  fails to beat buy-and-hold net of costs has produced work, not alpha.

## Interface

```python
# mqf/validation/robustness.py
def parameter_surface(spec, splits, cfg) -> SurfaceResult: ...
def cost_stress(spec, splits, multiples: Sequence[Decimal]) -> CostStressResult: ...
def regime_analysis(results, boundaries: Sequence[date]) -> RegimeResult: ...
def survivorship_delta(spec, splits, cfg) -> SurvivorshipResult: ...
def randomisation_baselines(spec, splits, n_iterations: int) -> BaselineResult: ...
```

## Detailed requirements

1. Each test returns a structured result with a `passed` flag, the measured value, the threshold,
   and a human-readable explanation. [G4](G4-strategy-registry-gate.md) consumes these directly.
2. Every test runs on the **stitched out-of-sample** curve from [G1](G1-validation-splits.md).
3. All randomisation is seeded and the seed is recorded, so a baseline result is reproducible.
4. Grid runs are the slow part; parallelise across parameter combinations and cache by
   `(spec_hash, param_combination, snapshot_hash)`. Full gauntlet target: under 15 minutes.
5. Thresholds live in config and are part of `config_hash`, so loosening one to pass a strategy is
   permanently visible in the run record.

## Acceptance criteria

- [ ] Parameter surface produced for a 2-parameter grid, with knife-edge detection firing on a
      synthetic spike fixture and not on a plateau fixture
- [ ] Cost stress reports the breakeven multiple and fails a strategy that dies before 2×
- [ ] Regime analysis reports per-regime metrics and sample sizes, and fails a single-regime edge
      lacking a stated reason
- [ ] Survivorship delta is computed, or is explicitly marked `UNQUANTIFIED` with a reason
- [ ] Random-entry baseline distribution is generated and the comparison percentile reported
- [ ] Shuffled-signal baseline is generated and compared
- [ ] The overfit reference strategy ([E6](E6-reference-strategy.md)) fails at least three of the
      five tests
- [ ] Full suite completes in under 15 minutes on the reference strategy

## Tests

`tests/unit/validation/test_robustness.py` with synthetic fixtures engineered to fail exactly one
test each — a spike-shaped parameter surface, a cost-fragile strategy, a single-regime edge, a
survivorship-dependent strategy, and a no-signal strategy. Each must fail its own test and pass the
others, which is what proves the tests are measuring distinct things.

## Traps

- The shuffled-signal baseline is the most informative and the most often omitted. Many "edges"
  turn out to be artifacts of trading a particular universe at a particular frequency, and only
  this test exposes that.
- Parameter surfaces are seductive to look at and easy to over-read. The gate uses the numeric
  criterion; the heatmap is for the human, and the human is the one being guarded against.
- Regime segmentation with too few trades per regime produces noise that looks like a finding.
  Always report sample size next to every per-regime metric.

## Config touched

`config/base.yaml`: `validation.knife_edge_threshold`, `validation.cost_multiples`,
`validation.regime_boundaries`, `validation.baseline_iterations`,
`validation.baseline_percentile`.
