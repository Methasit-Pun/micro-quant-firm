# E2 — Board lots, tick sizes, price bands, halts

| | |
|---|---|
| **Version** | v0.2 |
| **Epic** | E — Market and engine |
| **Size** | M (1–2 days) |
| **Depends on** | A2, B5 |
| **Blocks** | E4, F2, I3 |

## Objective

Encode the SET trading rules that determine whether an order is even possible: board lot size,
valid tick prices, daily price limits, the post-2023 dynamic price band, and halt state.

## Why it matters

[PRD constraints C2 and C6](../PRD.md). An order at an invalid tick or outside the band is rejected
by the exchange, so a backtest that fills it is simulating a trade that could not happen. At 50k
THB the board lot is also the binding constraint on position sizing — a 312 THB stock has a
31,200 THB minimum position, which is over half the account.

This module is shared verbatim by the backtest and, later, by live execution
([ARCHITECTURE.md D6](../ARCHITECTURE.md)), so the two can never disagree.

## Interface

```python
# mqf/market/rules.py
def board_lot(symbol: str, price: Decimal, cfg: MarketConfig) -> int: ...
def lots_affordable(cash: Decimal, price: Decimal, symbol: str, cfg: MarketConfig) -> int: ...
def tick_size(price: Decimal, cfg: MarketConfig) -> Decimal: ...
def round_to_tick(price: Decimal, side: Side, cfg: MarketConfig) -> Decimal:
    """Buy rounds down, sell rounds up — never in the trader's favour."""
def is_valid_tick(price: Decimal, cfg: MarketConfig) -> bool: ...

def daily_price_band(prev_close: Decimal, cfg: MarketConfig) -> tuple[Decimal, Decimal]:
    """Static ceiling/floor, default ±30%, tick-rounded."""
def dynamic_band(last_price: Decimal, cfg: MarketConfig) -> tuple[Decimal, Decimal]:
    """Post-2023 dynamic band, default ±10% from the latest price."""
def is_tradeable(symbol: str, d: date, ctx: MarketContext) -> TradeabilityResult:
    """Combines halt flag, calendar, band state, and listing status."""
```

## Detailed requirements

1. **Board lot: 100 shares** default, configurable, with a per-symbol override table for any
   exception. `lots_affordable` is the sizing primitive used by
   [F2](F2-portfolio-construction.md).
2. **Tick size table**, config-driven. Ships with this default, **flagged unverified** until the
   operator confirms it against the current SET spread table:

   | Price range (THB) | Tick |
   |---|---|
   | < 2 | 0.01 |
   | 2 – < 5 | 0.02 |
   | 5 – < 10 | 0.05 |
   | 10 – < 25 | 0.10 |
   | 25 – < 100 | 0.25 |
   | 100 – < 200 | 0.50 |
   | 200 – < 400 | 1.00 |
   | ≥ 400 | 2.00 |

   The table lives in `config/market.yaml` with `source_note` and `verified_on`, because SET has
   revised it before and will again. Boundary behaviour (is 25.00 in the 0.10 or 0.25 band?) must
   be tested explicitly at every boundary.
3. **Static band: ±30%** of the previous close, rounded to a valid tick. Orders outside it are
   rejected with rule ID `MKT_BAND_STATIC`.
4. **Dynamic band: ±10%** from the latest traded price (post-2023 reform). Model it as a
   *tradeability constraint with a halt*: when a simulated fill would breach it, the fill is capped
   at the band edge and the symbol is marked halted for the configured cooling period.
   Because tick data is out of scope, this is necessarily an approximation on daily bars — say so
   in the docstring and expose the cooling period as a parameter for
   [G3](G3-robustness-suite.md) robustness testing.
5. **Regime awareness.** The dynamic band did not exist before its introduction date. The rules
   engine takes a date and applies the rules that were in force then. Applying 2024 rules to 2018
   backtests is exactly the regime error [PRD C7](../PRD.md) warns about, and it is easy to commit
   here.
6. `is_tradeable` combines: trading calendar ([B5](B5-trading-calendar.md)), `is_halted` from the
   price row, listing/delisting window, and band state. It returns a reason code, not just a
   boolean, so the blotter can record why an order did not happen.
7. `round_to_tick` never rounds in the trader's favour. A buy limit rounds down, a sell limit
   rounds up. Favourable rounding is a quiet source of backtest optimism.

## Acceptance criteria

- [ ] Tick size correct at every table boundary, tested at exactly the boundary and at ±0.01
- [ ] `round_to_tick` rounds against the trader on both sides
- [ ] Static band computed from `prev_close` and tick-rounded; a beyond-band order is rejected with
      `MKT_BAND_STATIC`
- [ ] Dynamic band applies only on and after its effective date, and not before
- [ ] `lots_affordable(50000, 312.00)` returns 1 lot, not 160 shares
- [ ] A halted day returns `is_tradeable = False` with reason `HALTED`
- [ ] Config carries `source_note` and `verified_on` for the tick table and both bands

## Tests

`tests/golden/test_market_rules.py`: full tick boundary table, band arithmetic including the tick
rounding of band edges, regime-date switching, affordability at several price points, and
tradeability across a halt, a holiday, and a delisting.

## Traps

- The **tick table boundaries** are the most commonly mis-implemented part. Test at exact boundary
  values, not just mid-range ones.
- Band edges must themselves be valid ticks; an unrounded band edge produces an order price the
  exchange would reject.
- Modelling the dynamic band on daily bars is inherently approximate. Do not quietly pretend
  otherwise — record the approximation in the run artifact so the tearsheet can surface it.

## Config touched

`config/market.yaml` — owned entirely by this task: board lot, per-symbol overrides, tick table,
band percentages, band effective dates, cooling period.
