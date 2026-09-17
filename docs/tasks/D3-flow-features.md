# D3 — Investor-flow feature library

| | |
|---|---|
| **Version** | v0.2 |
| **Epic** | D — Features |
| **Size** | M (1–2 days) |
| **Depends on** | D1, B4 |
| **Blocks** | flow-based strategies, regime segmentation in G3 |

## Objective

Turn SET daily investor-type flows into usable features: net flow levels, streaks, z-scores, and
regime flags.

## Why it matters

This is the primary SET-specific thesis in [PRD §6](../PRD.md). The data is published daily, is
public, and is under-exploited by retail participants. A slow long-only book can position around
persistent flow regimes in a way a fast trader cannot monetise.

## Features to implement

| Name | Definition | Notes |
|---|---|---|
| `foreign_net_1d` | Foreign net value, THB | Market level |
| `foreign_net_5d`, `foreign_net_21d` | Rolling sums | The persistence horizon that matters |
| `foreign_net_z_60` | Rolling z-score of `foreign_net_1d` over 60 days | Scale-free across market-size eras |
| `foreign_streak` | Consecutive days of same-signed net flow | Captures the regime described in the PRD |
| `foreign_net_pct_turnover` | Foreign net / total market turnover | Normalises for market activity |
| `institution_net_*`, `retail_net_*`, `prop_net_*` | Same shapes for the other three types | Retail is often the mirror of foreign |
| `flow_regime` | Categorical: `FOREIGN_BUYING` / `FOREIGN_SELLING` / `NEUTRAL` from a z-score threshold | Used as a filter or a regime label |

## Detailed requirements

1. **These are market-level, not per-symbol.** SET publishes the breakdown for the market, not per
   stock. Every feature here is the same value for every symbol on a date. Make that explicit in
   the schema (a `market_feature = True` flag on the Feature class) so a developer does not later
   assume per-symbol semantics and build a cross-sectional rank on a constant.
2. Rolling windows use trading days via [B5](B5-trading-calendar.md).
3. Z-score windows must not span the definitional break identified in [B4](B4-investor-flows.md)
   (if an investor category was introduced mid-history). Emit null across the break rather than a
   value computed on inconsistent definitions.
4. `flow_regime` thresholds are parameters, exposed to `param_grid` so
   [G3](G3-robustness-suite.md) can test their robustness. A regime definition that only works at
   one threshold is not a regime.
5. Provide a `market_factor` join helper so a per-symbol panel can attach market-level features
   without an accidental cartesian product.
6. Because these features are identical across symbols, they are useful as **timing or filter**
   inputs, not as cross-sectional selectors. Document that in every docstring — it is the most
   likely misuse.

## Acceptance criteria

- [ ] All features registered and passing the D1 leakage harness
- [ ] Golden test: `foreign_streak` counts correctly across a sign flip and across a holiday
- [ ] A z-score window spanning a known definitional break yields null
- [ ] Joining market features to a 300-symbol panel produces exactly one row per (date, symbol)
- [ ] `flow_regime` classification is stable and reproduces a hand-labelled fixture period

## Tests

`tests/golden/test_flow_features.py` with a 120-day fixture including a sign flip, a holiday gap,
a definitional break, and a missing publication day.

## Traps

- A missing publication day is not a zero-flow day. Treating it as zero breaks streak counts and
  biases rolling sums toward zero.
- Flow features tempt over-reading: a foreign-selling streak is a *context*, and "foreign
  investors sold for 20 days so the market will bounce" is a hypothesis for the gauntlet
  ([G4](G4-strategy-registry-gate.md)) to falsify, not a conclusion to encode here.
- Because every symbol shares the value, a strategy using only flow features has an effective
  sample size of the number of *regimes*, not the number of symbol-days. That drastically reduces
  statistical power — [G2](G2-overfit-statistics.md) must account for it, and the strategy spec
  should say so in its hypothesis field.
