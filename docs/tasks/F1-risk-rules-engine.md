# F1 — Hard-coded risk rule engine

| | |
|---|---|
| **Version** | v0.2 |
| **Epic** | F — Risk |
| **Size** | M (1–2 days) |
| **Depends on** | A2, E2 |
| **Blocks** | F2, E3, I3 |

## Objective

A rule engine that every proposed order passes through, resizing or rejecting it according to
fixed limits, and recording which rule bound it.

## Why it matters

[PRD §8.6](../PRD.md): risk rules are code, never judgment, and never optional. With 8–15 positions
at 50k THB, a single fraud case (Stark Corp, More Corporation) can take a meaningful share of the
book to zero. The position cap is what makes that survivable. This engine is also the component
that, in v3.0, stands between an automated system and a real account.

## Interface

```python
# mqf/risk/engine.py
@dataclass(frozen=True)
class ProposedOrder:
    symbol: str
    side: Side
    target_qty: int          # shares, board-lot aligned
    ref_price: Decimal
    trade_date: date

@dataclass(frozen=True)
class RiskDecision:
    approved_qty: int              # 0 means rejected
    binding_rules: tuple[str, ...] # rule IDs that resized or rejected
    notes: tuple[str, ...]

class RiskEngine:
    def __init__(self, cfg: RiskConfig) -> None: ...
    def apply(self, order: ProposedOrder, state: PortfolioState, ctx: MarketContext) -> RiskDecision: ...
    def check_portfolio(self, state: PortfolioState, ctx: MarketContext) -> list[Breach]: ...
```

## Rules

| Rule ID | Rule | Default | Action |
|---|---|---|---|
| `RSK_POS_WEIGHT` | Max weight per name | 15% of NAV | Resize down to the cap |
| `RSK_MAX_POSITIONS` | Max concurrent positions | 15 | Reject new entries at the cap |
| `RSK_LIQUIDITY` | Position value ≤ pct of 20-day ADV | 1% | Resize down |
| `RSK_SECTOR` | Max weight per SET sector | 35% | Resize down |
| `RSK_CASH` | Cash never negative; gross ≤ 100% | hard | Resize down |
| `RSK_NO_SHORT` | Negative position quantity | hard | Reject and raise |
| `RSK_STOP_LOSS` | Per-name stop | −20% | Force exit |
| `RSK_DRAWDOWN` | Portfolio drawdown kill-switch | −25% | Block new entries, emit flatten list |
| `RSK_MIN_NOTIONAL` | Order below `min_economic_notional` from [E1](E1-cost-model.md) | — | Reject with a cost explanation |
| `RSK_TRADEABLE` | Symbol not tradeable per [E2](E2-market-rules-engine.md) | hard | Reject |

## Detailed requirements

1. **Order of evaluation is defined and tested.** Hard rejections first (`RSK_NO_SHORT`,
   `RSK_TRADEABLE`), then resizing rules in a documented order, then the board-lot realignment,
   then the minimum-notional check on the *final* quantity. Order matters: resizing to a cap can
   push an order below the economic minimum, and that must be caught after the resize, not before.
2. **Board-lot re-alignment after every resize.** A cap of 15% rarely lands on a lot boundary;
   the engine rounds **down** to the nearest lot, never up. Rounding up to hit a target weight is
   how a cap gets breached.
3. `binding_rules` lists every rule that changed the order, in application order. This is what
   appears in the blotter and on the order sheet, and it is the answer to "why did I only buy one
   lot".
4. **No override path.** No `force=True`, no `ignore_rules`, no config flag to disable a rule at
   runtime. Limits are changed by editing `config/risk.yaml`, which changes `config_hash`, which is
   visible in every subsequent run. A test asserts no public function accepts an override argument.
5. `check_portfolio` runs independently of any order, so the daily monitor ([J2](J-monitoring.md))
   can detect drift breaches caused by price moves rather than by trading.
6. `RSK_DRAWDOWN` computes drawdown from the running peak NAV within the run, and its state is part
   of `PortfolioState` so it survives a restart in the v2.0 paper loop.
7. Every rule is independently unit-testable with a synthetic `PortfolioState`; no rule may require
   a full backtest to exercise.

## Acceptance criteria

- [ ] A proposed order at 25% of NAV is resized to exactly the lot count nearest **below** 15%
- [ ] The 16th position is rejected with `RSK_MAX_POSITIONS`
- [ ] An order exceeding 1% of ADV is resized, and the resize is visible in `binding_rules`
- [ ] An order resized below the economic minimum is then rejected with `RSK_MIN_NOTIONAL`
- [ ] A negative quantity raises, and no code path can write one to the ledger
- [ ] Buying with insufficient cash resizes rather than producing negative cash
- [ ] At the drawdown threshold, new entries are blocked and a flatten list is emitted
- [ ] No public function accepts an override parameter (introspection test)
- [ ] Sector cap uses point-in-time sector from [B2](B2-security-master.md), not today's sector

## Tests

`tests/unit/risk/`: one test per rule at, just below, and just above its threshold; plus ordering
tests proving that resize-then-check-minimum behaves correctly, and that two simultaneously binding
rules both appear in `binding_rules`.

## Traps

- The interaction between the position cap and the board lot is the subtle part at this account
  size. With 50k THB and a 15% cap (7,500 THB), a stock above ~75 THB cannot be held at target
  weight at all — one lot already breaches the cap. Decide explicitly: reject the name, or allow a
  single lot with a documented cap breach. **Recommendation: reject**, and let
  [C4](C4-universe-builder.md) filter those names out of the universe up front so the situation
  never reaches the risk engine.
- Sector data is point-in-time. Using today's sector classification for a 2018 portfolio is a leak,
  small but real.

## Config touched

`config/risk.yaml` — owned entirely by this task.
