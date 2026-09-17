# D4 — `StrategySpec` format and loader

| | |
|---|---|
| **Version** | v0.2 |
| **Epic** | D — Features |
| **Size** | M (1–2 days) |
| **Depends on** | D1, A2, C4 |
| **Blocks** | E3, E6, G1–G4 |

## Objective

A declarative YAML format describing a complete strategy — universe, features, signal, entry/exit,
rebalance, sizing, parameters — that the backtest engine and the validation gauntlet both consume.

## Why it matters

If strategies are Python scripts, every one is a new opportunity to bypass the risk engine, skip
the gate, or introduce a leak. A declarative spec makes strategies comparable, hashable,
grid-searchable, and impossible to write without going through the sanctioned path.

## Format

```yaml
id: reversal_midcap_v1
hypothesis: >
  Retail-driven overreaction in liquid SET mid-caps mean-reverts over 1 to 3 weeks.
  Foreign flow regime is used only as a filter, not as a selector.
version: 1
author: methasit
created: 2026-09-17

universe: liquid_set            # named preset from config/base.yaml

features:
  - name: rev_z_21
    params: {n: 21, winsorize: 0.02}
  - name: adv_20
  - name: vol_63
  - name: foreign_net_z_60

signal:
  expression: "-1 * rev_z_21"   # restricted expression over declared features
  filters:
    - "adv_20 > 10000000"
    - "vol_63 < 0.60"

entry:
  rank: top_n
  n: 10
  min_score: 0.5

exit:
  rules:
    - holding_days_gte: 21
    - score_below: 0.0
    - stop_loss_pct: 0.20

rebalance:
  frequency: weekly             # daily | weekly | monthly | on_signal
  day: monday
  execution: next_open          # next_open | next_close | same_close (disallowed)

sizing:
  method: equal_weight          # equal_weight | score_weight | inverse_vol
  target_positions: 10

params:
  lookback: 21
param_grid:
  lookback: [10, 15, 21, 30, 42]
  n: [5, 10, 15]
```

## Detailed requirements

1. Pydantic models with **strict validation**: unknown keys are errors, feature names must exist in
   the registry, and referenced features must cover every name used in `signal.expression` and
   `signal.filters`.
2. **`hypothesis` is required and must be non-trivial** (minimum length enforced). A strategy
   without a stated economic rationale is a data-mining result, and [G2](G2-overfit-statistics.md)
   treats it as such. This field appears verbatim on the tearsheet and in the gate report.
3. **Restricted expression language.** Parse `signal.expression` and `filters` into an AST
   permitting only: declared feature names, numeric literals, arithmetic, comparisons, boolean
   operators, and a small allow-listed function set (`rank`, `zscore`, `clip`, `abs`, `log`).
   **No `eval`.** An expression referencing an undeclared name fails at load.
4. `execution: same_close` is rejected at validation with a message explaining that executing on
   the close of the signal date is look-ahead. The option exists only to be refused, because
   someone will try it.
5. `param_grid` drives [G3](G3-robustness-suite.md). Every key in `param_grid` must exist in
   `params` or in a feature's `params`, and the current value must be a member of its grid — so the
   chosen parameter is always inside the tested neighbourhood.
6. `spec_hash` over the canonical form, stable against comment and key-order changes. It, plus
   `config_hash` and `data_snapshot_hash`, identifies a run completely.
7. A `mqf strategy validate --spec PATH` path that checks a spec without running it.
8. Versioning: changing a spec requires incrementing `version`. The registry
   ([G4](G4-strategy-registry-gate.md)) keys promotion status on `(id, version)`, so an edited
   strategy is a new candidate and must re-pass the gate.

## Acceptance criteria

- [ ] A valid spec loads, hashes stably, and round-trips to canonical YAML
- [ ] An unknown feature name fails at load with a message naming the feature and the registry
- [ ] An expression referencing an undeclared feature fails at load
- [ ] `eval` appears nowhere in the codebase (enforced by a grep test)
- [ ] `execution: same_close` is rejected with the look-ahead explanation
- [ ] An empty or boilerplate `hypothesis` fails validation
- [ ] A `param_grid` key absent from `params` fails validation
- [ ] Editing a spec without incrementing `version` is detected by the registry as a mismatch

## Tests

`tests/unit/strategy/`: validation failures one per rule, hash stability, expression parsing
including rejection of function calls outside the allow list, grid consistency.

## Traps

- The expression language will feel limiting and someone will want `eval`. That is precisely the
  boundary being defended: an arbitrary Python expression can read anything, including the future.
- Keep sizing methods few. With board lots at 50k THB, the difference between equal weight and an
  optimiser is dominated by lot rounding ([F2](F2-portfolio-construction.md)).
