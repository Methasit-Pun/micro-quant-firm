# E1 — SET cost model

| | |
|---|---|
| **Version** | v0.2 |
| **Epic** | E — Market and engine |
| **Size** | M (1–2 days) |
| **Depends on** | A2 |
| **Blocks** | E4, E5, F2, G3, every performance number |

## Objective

An exact model of what a round trip costs in a Thai retail cash account: commission with its
minimum, SET trading fee, TSD clearing fee, regulatory fee, and VAT — reconcilable line by line to
a real broker confirmation.

## Why it matters

[PRD constraint C1](../PRD.md): a round trip costs roughly 0.3–0.5%. At 50,000 THB, cost is the
dominant term in the expectancy of nearly every candidate strategy. A cost model that is 10 bps
optimistic will promote strategies that lose money, and it will do so confidently. This is the
highest-leverage correctness task in the project.

**Build this early** — it has no dependency beyond config, and [ROADMAP.md §3](../ROADMAP.md)
recommends it as a day-one task for a second developer.

## Interface

```python
# mqf/market/costs.py
@dataclass(frozen=True)
class CostBreakdown:
    gross: Decimal            # qty * price
    commission: Decimal       # before VAT, after minimum
    commission_is_minimum: bool
    trading_fee: Decimal      # SET
    clearing_fee: Decimal     # TSD
    regulatory_fee: Decimal
    vat: Decimal
    total_cost: Decimal
    net_cash_flow: Decimal    # negative for a buy, positive for a sell
    cost_bps: Decimal         # total_cost / gross * 10000

def cost_of_side(qty: int, price: Decimal, side: Side, cfg: CostConfig) -> CostBreakdown: ...
def round_trip_cost_bps(price: Decimal, qty: int, cfg: CostConfig) -> Decimal: ...
def breakeven_move_pct(price: Decimal, qty: int, cfg: CostConfig) -> Decimal:
    """The move required just to cover a round trip. The single most useful number in the system."""
def min_economic_notional(cfg: CostConfig, max_cost_bps: Decimal) -> Decimal:
    """Below this notional, the commission minimum makes the trade uneconomic."""
```

## Detailed requirements

1. **All arithmetic in `Decimal`.** Rounding to 0.01 THB at each published step, matching broker
   convention. Document the rounding order, since it changes the result by satang and golden tests
   must match exactly.
2. Components, each a separate config field with its own `source_note` and `verified_on`
   ([A2](A2-config-system.md)):

   | Component | Default (unverified) | Basis |
   |---|---|---|
   | Commission | 0.157% per side | Retail internet tier; **PRD Q1 confirmed 2026-09-18** (Cash Balance, online, e-confirmation) |
   | Minimum commission | configurable, per-trade or per-day | Varies by broker; the per-day basis matters at this size |
   | SET trading fee | 0.005% | Per side |
   | TSD clearing fee | 0.001% | Per side |
   | Regulatory fee | 0.001% | Per side |
   | VAT | 7% | Applied to commission and fees per `vat_applies_to` |

   **Every default ships marked unverified** and `mqf` prints a warning on any run whose
   `CostConfig.verified_on` is older than 180 days.
3. **Minimum commission handling is the point.** With a per-day minimum, cost per trade depends on
   the rest of the day's trading. Implement both bases:
   - `per_trade`: each order pays at least the minimum.
   - `per_day`: the minimum applies once per day across all orders; the engine must therefore
     compute costs at end of day, not per order in isolation.
   The `per_day` basis is what makes many small rebalance trades uneconomic, and modelling it as
   `per_trade` would overstate cost while modelling it as zero would understate it.
4. Commission tiers by notional, if the broker has them, as an ordered tier table.
5. `breakeven_move_pct` and `min_economic_notional` are exposed on the CLI and printed on every
   tearsheet. At 50k THB with 10 positions, the operator should be able to see instantly that a
   5,000 THB position paying a 50 THB minimum commission each way needs a ~2% move just to break
   even — which reshapes what strategies are viable.
6. No float anywhere in this module; enforce with a test that inspects annotations.

## Acceptance criteria

- [ ] **Golden reconciliation:** hand-computed buy of 1,000 shares at 34.50 THB matches the
      breakdown line by line to 0.01 THB
- [ ] Same for a sell, including VAT treatment
- [ ] Minimum commission applies on a 2,000 THB order and `commission_is_minimum` is true
- [ ] `per_day` basis charges the minimum once across three same-day orders
- [ ] Round-trip cost on a mid-size order lands in the 0.3–0.5% range from [PRD C1](../PRD.md);
      if it does not, the config is wrong and the test says so
- [ ] A stale `verified_on` produces a warning on every run
- [ ] No float in the module (annotation test)

## Tests

`tests/golden/test_costs.py` with a table of 20 hand-computed cases: small/large notional, buy/sell,
minimum applied and not, tiered and flat, per-day and per-trade. **Replace the hand-computed values
with values from real broker confirmations as soon as the operator has them** — that is the
acceptance evidence for [PRD goal G2](../PRD.md).

## Traps

- VAT applies to the commission (and, depending on broker, to fees). Getting the VAT base wrong is
  a ~7% error on the largest cost component.
- The per-day commission minimum is easy to miss and materially changes the economics of frequent
  small rebalances — exactly the behaviour a naive optimiser will propose.
- Do not model cost as a flat bps figure "for simplicity". The whole reason this project models
  costs explicitly is that flat bps hides the minimum-commission cliff at small notionals.

## Config touched

`config/costs.yaml` — owned entirely by this task.
