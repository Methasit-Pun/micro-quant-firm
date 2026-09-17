# F2 — Target weights to board-lot orders

| | |
|---|---|
| **Version** | v0.2 |
| **Epic** | F — Risk |
| **Size** | M (1–2 days) |
| **Depends on** | F1, E2, E1 |
| **Blocks** | E3, I3 |

## Objective

Turn a set of target weights into a concrete list of whole-board-lot orders that fit the available
cash, respect every risk rule, and leave the residual cash accounted for.

## Why it matters

[PRD constraint C3](../PRD.md): at 50,000 THB, board-lot granularity dominates. The gap between
"target 10% in a 42 THB stock" (5,000 THB, i.e. 1.19 lots) and what can actually be bought (1 lot,
4,200 THB) is the difference between a backtest and reality. Most backtesting libraries paper over
exactly this, which is why the engine is custom.

## Interface

```python
# mqf/backtest/portfolio.py
@dataclass(frozen=True)
class TargetWeight:
    symbol: str
    weight: Decimal          # fraction of NAV
    score: Decimal           # for priority when cash is short

@dataclass(frozen=True)
class ConstructionResult:
    orders: tuple[ProposedOrder, ...]
    unfilled_targets: Mapping[str, str]   # symbol -> reason
    projected_cash: Decimal
    projected_weights: Mapping[str, Decimal]

def construct(
    targets: Sequence[TargetWeight],
    state: PortfolioState,
    ctx: MarketContext,
    risk: RiskEngine,
    cfg: SizingConfig,
) -> ConstructionResult: ...
```

## Detailed requirements

1. **Sells before buys.** Compute exits first so their proceeds are available for entries. In a
   cash account there is no leverage, so the ordering is not cosmetic — it determines what can be
   bought at all. Model settlement explicitly: SET is T+2 (configurable), and whether proceeds are
   available same-day depends on the broker. Default to the conservative assumption (not available
   until settlement) and expose it as a config flag, because the optimistic assumption inflates
   turnover-heavy backtests.
2. **Lot rounding is always down.** Never round up to reach a target weight; that breaches the
   position cap and overspends cash.
3. **Priority when cash is short.** Allocate by descending `score`, then by ascending price (so
   more names get filled), and record why each unfilled target was skipped. The tie-break rule must
   be deterministic — a non-deterministic tie-break breaks reproducibility
   ([PRD G5](../PRD.md)).
4. **Cash buffer.** Reserve a configurable buffer (default 2% of NAV) for costs and price movement
   between signal and execution. Without it, the last order in a rebalance routinely fails on
   insufficient cash after commission.
5. **Turnover minimisation.** If the current position is already within `rebalance_tolerance`
   (default 20% relative) of its target, do not trade. Given the cost structure in
   [E1](E1-cost-model.md), small corrective trades are almost always negative expectancy. This
   single rule usually improves net performance more than any signal refinement.
6. Every order passes through `RiskEngine.apply` before entering the result. Construction never
   bypasses risk, even when it "knows" the order is within limits.
7. Sizing methods: `equal_weight`, `score_weight`, `inverse_vol`. Each produces target weights that
   are then subject to the same lot and risk pipeline, so the method changes intent, never the
   constraint path.
8. `projected_weights` and `projected_cash` are computed post-rounding, so the caller sees what the
   portfolio will actually look like, not what was intended.

## Acceptance criteria

- [ ] 50,000 THB, 10 equal-weight targets, prices from 3 to 90 THB: output is whole lots, total cost
      including commission is within the cash buffer, and no target is over its cap
- [ ] A 312 THB stock with a 15% cap produces no order (one lot breaches the cap), with reason
      recorded
- [ ] Sells are sequenced before buys, and with `settlement_available_immediately = false` their
      proceeds are not spent on the same day
- [ ] A position within `rebalance_tolerance` of target generates no order
- [ ] With insufficient cash, targets fill in score order and the skipped ones are explained
- [ ] Two runs with identical inputs produce identical order lists (determinism)
- [ ] Residual cash plus position value equals NAV to 0.01 THB

## Tests

`tests/golden/test_construction.py` with a fixture portfolio and a table of hand-computed expected
order lists across: plenty of cash, tight cash, a high-priced name, an already-on-target position,
and a forced exit from a stop.

## Traps

- **The rounding direction is not a detail.** Rounding up "to get closer to target" is how a
  backtest quietly exceeds its own risk limits and its own cash.
- Rebalancing every signal change looks great in a zero-cost backtest and is ruinous at a per-day
  minimum commission. The tolerance band is what makes low turnover real rather than aspirational.
- With 8–15 positions, a single unfilled target changes portfolio weights materially. Do not treat
  `unfilled_targets` as a debug detail; it belongs on the tearsheet.

## Config touched

`config/risk.yaml`: `sizing.cash_buffer_pct`, `sizing.rebalance_tolerance`,
`sizing.settlement_days`, `sizing.settlement_available_immediately`.
