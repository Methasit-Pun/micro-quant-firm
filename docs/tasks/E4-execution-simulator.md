# E4 — Execution simulator: fills, slippage, participation

| | |
|---|---|
| **Version** | v0.2 |
| **Epic** | E — Market and engine |
| **Size** | M (1–2 days) |
| **Depends on** | E1, E2 |
| **Blocks** | E3, E5 |

## Objective

Decide whether a queued order fills, at what price, and for how much — accounting for slippage,
the volume a 50k THB account can realistically take from a thin SET name, price bands, and halts.

## Why it matters

[PRD risk row "illiquidity is a trap"](../PRD.md): small-cap edges frequently cannot be entered or
exited at the backtested price. The fill model is where that reality enters the simulation, and
where an optimistic assumption does the most quiet damage.

## Interface

```python
# mqf/backtest/execution.py
@dataclass(frozen=True)
class Fill:
    symbol: str
    side: Side
    qty: int                  # may be less than requested
    price: Decimal            # tick-valid
    costs: CostBreakdown
    unfilled_qty: int
    reason: str | None        # why partially or wholly unfilled

def simulate_fill(
    order: ApprovedOrder, bar: PriceBar, ctx: MarketContext, cfg: ExecutionConfig,
) -> Fill: ...
```

## Detailed requirements

1. **Reference price** by `execution_timing`: `next_open` uses the open, `next_close` the close.
   Never the high or low — assuming a fill at the day's best price is the most flattering
   assumption available and it is never achievable systematically.
2. **Slippage model**, configurable, default `spread_plus_impact`:
   - half the tick size ([E2](E2-market-rules-engine.md)) as the spread component;
   - plus an impact term scaling with participation: `impact_bps = k × (order_value / adv_20)`.
   `k` is a config parameter and a `param_grid` candidate for [G3](G3-robustness-suite.md).
   Slippage always works against the trader.
3. **Participation cap:** a single day's fill cannot exceed `max_participation_pct` (default 10%)
   of that day's traded value. The remainder either carries to the next day or cancels, per
   `unfilled_policy`. At 50k THB this rarely binds — which is itself worth showing, since it is one
   of the few advantages of small size, and the cap becomes critical in the capacity analysis in
   [H1](H1-metrics-library.md).
4. **Band and halt handling** via [E2](E2-market-rules-engine.md): no fill on a halted day; a fill
   price is capped at the band edge; an order whose limit lies outside the band does not fill and
   records the reason.
5. **Gap handling:** if the open gaps beyond the intended limit price, the order does not fill.
   Filling at the limit price when the market gapped through it is a classic backtest fantasy,
   especially for stop orders.
6. **Zero-volume days** produce no fill, with reason `NO_VOLUME`.
7. Every fill records its full `CostBreakdown` from [E1](E1-cost-model.md), so the blotter can be
   reconciled against a broker statement later.
8. Slippage assumptions are recorded in the run artifact and must be revisited against measured
   slippage once the v2.0 paper loop has data ([I4](I-paper-loop.md)). The assumption is a
   hypothesis, not a fact.

## Acceptance criteria

- [ ] A fill at `next_open` uses the open price plus slippage in the adverse direction
- [ ] Slippage is never favourable, on either side, under any config
- [ ] An order for 30% of a day's traded value fills at most `max_participation_pct` and carries or
      cancels the rest per policy
- [ ] A halted day produces no fill, with reason `HALTED`
- [ ] A gap through a limit price produces no fill
- [ ] A zero-volume day produces no fill
- [ ] Every fill carries a complete cost breakdown that ties to [E1](E1-cost-model.md)

## Tests

`tests/golden/test_execution.py`: hand-computed fills across normal, thin, halted, gapped,
band-limited, and zero-volume bars, each with expected price, quantity, and costs.

## Traps

- **Daily bars cannot tell you the intraday path.** Every fill model on daily data is an
  approximation; the honest response is to be conservative and to measure actual slippage in v2.0,
  then feed it back. Document the approximation in the artifact rather than in a comment.
- The participation cap and the liquidity cap in [F1](F1-risk-rules-engine.md) are different
  controls: the risk rule limits *position size relative to ADV*, the participation cap limits
  *daily fill rate*. A strategy can pass one and fail the other; keep both.
- Do not let `unfilled_policy: carry` silently accumulate a queue of stale orders. Cap the carry
  horizon (default 2 days) and cancel beyond it, recording the cancellation.

## Config touched

`config/base.yaml`: `execution.slippage_model`, `execution.impact_k`,
`execution.max_participation_pct`, `execution.unfilled_policy`, `execution.carry_days`.
