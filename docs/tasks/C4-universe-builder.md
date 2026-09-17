# C4 — Universe builder

| | |
|---|---|
| **Version** | v0.1 |
| **Epic** | C — Store |
| **Size** | M (1–2 days) |
| **Depends on** | C2, B2 |
| **Blocks** | D1, E3, G3 |

## Objective

Compute, for any historical trade date, the set of securities that were actually tradeable at that
date given liquidity, price, board, and listing-history filters — with a rejection reason for
every excluded name.

## Why it matters

The universe is where survivorship bias enters or is excluded, and where liquidity realism is
enforced. At 50k THB the operator cannot trade a name with 200k THB of daily turnover without
being most of the volume, so the universe filter is a risk control, not a convenience.

## Interface

```python
# mqf/universe/builder.py
@dataclass(frozen=True)
class UniverseConfig:
    min_adv_thb: Decimal = Decimal("5000000")   # 20-day average daily traded value
    adv_window: int = 20
    min_price_thb: Decimal = Decimal("1.0")
    max_price_thb: Decimal | None = None        # a very high price makes one lot unaffordable
    boards: tuple[str, ...] = ("SET",)          # PRD Q4: is mai included?
    index_member: str | None = None             # v1.1, requires B8
    min_listing_days: int = 250
    exclude_halted: bool = True
    max_symbols: int | None = None              # rank by ADV if set

@dataclass(frozen=True)
class UniverseResult:
    trade_date: date
    symbols: tuple[str, ...]
    rejections: Mapping[str, str]               # symbol -> reason code
    config_hash: str

def build_universe(reader: AsOfReader, cfg: UniverseConfig, trade_date: date) -> UniverseResult: ...
def build_universe_panel(reader, cfg, start: date, end: date) -> pl.DataFrame: ...
```

## Detailed requirements

1. **Point-in-time.** All inputs come through `as_of(trade_date)`. A name delisted in 2019 must
   appear in the universe for 2018 dates. This is the mechanism that makes the survivorship delta
   in [G3](G3-robustness-suite.md) measurable.
2. Rejection reason codes: `LOW_ADV`, `LOW_PRICE`, `HIGH_PRICE`, `WRONG_BOARD`, `INSUFFICIENT_HISTORY`,
   `HALTED`, `DELISTED`, `NOT_YET_LISTED`, `MISSING_DATA`, `RANK_CUTOFF`. Every excluded symbol gets
   exactly one, chosen by a documented precedence order.
3. **Affordability check specific to this account size:** a name whose single board lot exceeds
   `max_position_weight × capital` cannot be held at target weight. Report it (`HIGH_PRICE`) rather
   than discovering it at order time. With 50k THB and a 15% cap, one lot must cost under ~7,500
   THB, meaning a price under ~75 THB. This filter alone reshapes the tradeable universe and the
   operator should see its effect explicitly.
4. `build_universe_panel` returns a `(date, symbol, in_universe, reason)` frame for a range, used
   by the backtest loop; it must be efficient enough for a 10-year daily run (vectorised, not a
   Python loop per date).
5. ADV uses traded **value** in THB, not share volume. Share volume across a price range is not
   comparable.
6. `mqf universe show --date D --show-rejected` prints the included set with ADV and price, and
   optionally the rejected set grouped by reason — the fastest way to sanity-check a filter change.

## Acceptance criteria

- [ ] A name delisted in 2019 appears in `build_universe(date(2018, 6, 1))`
- [ ] A name whose ADV fell below the threshold drops out on the correct date, not retroactively
- [ ] Every excluded symbol has exactly one reason code, per the documented precedence
- [ ] The affordability filter excludes a 900 THB stock under default risk config, with `HIGH_PRICE`
- [ ] A 10-year daily panel builds in under 10 s
- [ ] Universe composition is stable under re-run (same config, same snapshot, same result)

## Tests

`tests/unit/universe/`: PIT inclusion of dead names, threshold boundary behaviour, reason
precedence, affordability filter against `RiskConfig`, panel performance (marked `slow`).

## Traps

- Filtering on **today's** ADV rather than as-of ADV is a classic look-ahead: it selects names that
  became liquid later. The `as_of` layer prevents it only if the ADV is computed from as-of data.
- Setting `min_adv_thb` too low produces backtests full of names that cannot absorb even a 7,500
  THB order. Cross-check the setting against the liquidity cap in [F1](F1-risk-rules-engine.md);
  they should tell a consistent story.
- If mai is included (PRD Q4), expect a materially larger and less liquid universe. Run the
  universe both ways once and look at the ADV distribution before deciding.

## Config touched

`config/base.yaml`: a named `universe.<name>` block per preset, so a strategy spec can reference
`universe: liquid_set` rather than inlining thresholds.
