# D2 — Price and volume feature library

| | |
|---|---|
| **Version** | v0.2 |
| **Epic** | D — Features |
| **Size** | M (1–2 days) |
| **Depends on** | D1 |
| **Blocks** | E6, any price-based strategy |

## Objective

The baseline feature set: momentum, reversal, volatility, and liquidity measures, each registered,
tested, and leakage-clean.

## Why it matters

These support two of the four alpha theses in [PRD §6](../PRD.md) — retail overreaction and
mean reversion in liquid mid-caps — and they provide the inputs to risk sizing (ATR stops) and
liquidity caps (ADV).

## Features to implement

| Name | Definition | Params | Notes |
|---|---|---|---|
| `ret_1d`, `ret_5d`, `ret_21d`, `ret_63d`, `ret_252d` | Trailing total return over N trading days | `n` | Adjusted prices |
| `mom_12_1` | Return from t−252 to t−21 (skip the most recent month) | — | The skip avoids short-term reversal contaminating momentum |
| `rev_z_21` | Cross-sectional z-score of `ret_21d`, sign-flipped | `n`, `winsorize` | The core reversal signal |
| `zscore_price_60` | (price − rolling mean) / rolling std | `n` | Per-symbol time-series z-score |
| `vol_21`, `vol_63` | Annualised std of daily returns | `n` | Used by vol targeting and the volatility filter |
| `atr_14` | Average true range | `n` | Feeds the ATR stop option in [F1](F1-risk-rules-engine.md) |
| `adv_20`, `adv_60` | Rolling mean of daily traded **value** in THB | `n` | Universe and liquidity cap input |
| `turnover_20` | ADV / market capitalisation | `n` | Needs shares outstanding; may be deferred to v1.1 |
| `dist_from_high_252` | Price / 252-day high − 1 | `n` | Drawdown-style feature |
| `gap_open` | Open / previous close − 1 | — | Overnight reaction |
| `range_pct` | (high − low) / close | — | Intraday volatility proxy |
| `up_days_ratio_21` | Fraction of positive days in the window | `n` | Simple trend quality |

## Detailed requirements

1. Every feature uses the sanctioned helpers from [D1](D1-feature-framework.md). No raw rolling
   calls with a `center` argument, no negative shifts.
2. **Winsorisation is a parameter, not a default.** Where a feature is prone to outliers (returns
   on thin names after a halt), expose `winsorize: float | None` and record the choice in the spec.
3. Volatility and ATR use adjusted prices; a split must not register as a volatility event. Add a
   test asserting exactly this on a known split.
4. ADV uses `value_thb` from the source where available, not `volume × close` — the two differ on
   days with wide intraday ranges, and the published value is the one that matters for liquidity.
5. Handle halted days explicitly: a halted day has no valid return. Choose per feature between
   excluding the day from the window or treating it as a zero return, document the choice in the
   docstring, and keep it consistent across features that get compared.
6. Each feature declares its minimum viable window; a symbol with insufficient history yields null
   rather than a value computed on a short window.

## Acceptance criteria

- [ ] Every feature registered, documented, and passing the D1 leakage harness in CI
- [ ] Hand-computed golden test per feature on a small fixture (5 symbols × 30 days)
- [ ] A 2-for-1 split does not produce a volatility or return spike in adjusted-price features
- [ ] A halted day does not produce a spurious return in any feature
- [ ] A symbol with 10 days of history yields null for a 21-day feature, not a value
- [ ] Cross-sectional features handle a date where the universe changes size

## Tests

`tests/golden/test_price_features.py`: a 5-symbol × 60-day fixture with hand-computed expected
values in a CSV, including a split, a halt, a new listing, and a delisting.

## Traps

- `mom_12_1` skipping the last month is deliberate and standard; implementing it as a plain 12-month
  return produces a materially different (and usually worse) signal.
- On thin SET names, a single trade can set the close. Returns on such names are noise; the
  liquidity filter in [C4](C4-universe-builder.md) is what protects the features, not the features
  themselves.
