# H1 — Performance and cost metrics

| | |
|---|---|
| **Version** | v1.0 |
| **Epic** | H — Reporting |
| **Size** | M (1–2 days) |
| **Depends on** | E3, E5 |
| **Blocks** | H2, H3, G1–G4 |

## Objective

Compute every performance, risk, cost, and capacity metric from a run artifact, with the
cost-specific measures that matter at 50k THB and are absent from standard libraries.

## Why it matters

These numbers are the interface between the engine and every judgement made about a strategy. The
gate uses them as thresholds, so an incorrectly computed Sharpe does not just mislead — it
promotes.

## Metrics

### Return and risk

| Metric | Notes |
|---|---|
| Total return, CAGR | Net of all costs |
| Sharpe ratio | Annualised; **state the risk-free rate** (Thai policy rate, config) |
| Sortino ratio | Downside deviation |
| Max drawdown, drawdown duration | Both matter; a 20% drawdown lasting two years is a different experience from one lasting two months |
| Calmar ratio | CAGR / max DD |
| Volatility (annualised) | |
| Skew, excess kurtosis | Inputs to [G2](G2-overfit-statistics.md); a concentrated long-only book is meaningfully non-normal |
| Beta and correlation to SET | A long-only Thai book is largely beta; the metric that matters is what is left after it |
| Alpha vs SET | Net of costs |

### Trade statistics

| Metric | Notes |
|---|---|
| Number of trades, hit rate | |
| Average win, average loss, win/loss ratio | |
| Average holding period | Should match the strategy's stated intent; a large mismatch is a bug or a misunderstanding |
| Largest win, largest loss | Concentration risk in practice |
| Trades per year, turnover (annualised) | The low-turnover mandate made measurable |

### Cost metrics (the ones that matter here)

| Metric | Notes |
|---|---|
| Total costs in THB, and in bps of average NAV | |
| **Cost as a fraction of gross return** | The single most important number at this capital size |
| Average cost per trade in bps | Exposes the minimum-commission cliff |
| Number of trades paying the commission minimum | If most trades hit the minimum, positions are too small |
| Breakeven move required per trade | From [E1](E1-cost-model.md) |
| Cost drag on CAGR | Gross CAGR minus net CAGR |

### Capacity and practicality

| Metric | Notes |
|---|---|
| Capacity estimate | Largest capital at which the strategy still executes within the participation cap |
| Average and worst position ADV participation | |
| Number of days with unfilled targets | From [F2](F2-portfolio-construction.md); high counts mean the backtest is more optimistic than it looks |
| Average number of positions, average cash drag | Board-lot residual cash is a real drag at this size |
| Lot-rounding error | Average absolute difference between target and achieved weights |

## Detailed requirements

1. Pure functions over a `RunArtifact`; no recomputation of the backtest, no I/O.
2. **Annualisation uses trading days from [B5](B5-trading-calendar.md)** (roughly 245 for SET), not
   252 assumed from US markets. Small, but it propagates into every ratio and into the gate
   thresholds.
3. Risk-free rate is config, sourced and dated, and stated on every report showing a Sharpe. A
   Sharpe quoted without its risk-free rate is not a number anyone can check.
4. Every metric is computed on the **net** equity curve; gross figures are reported only alongside
   their net counterparts, explicitly labelled.
5. Metrics are also computed per regime and per split, so [G3](G3-robustness-suite.md) and
   [G1](G1-validation-splits.md) can consume them directly rather than reimplementing.
6. `metrics.json` is schema-versioned; adding a metric must not break an older run artifact.
7. Handle degenerate cases explicitly and without crashing: zero trades, zero volatility, a
   sub-one-year window, a single position throughout. Each returns a documented sentinel rather
   than a misleading number.

## Acceptance criteria

- [ ] Every metric hand-verified against a small fixture run with computable expected values
- [ ] Sharpe uses SET trading days and the configured risk-free rate, both stated in the output
- [ ] Cost-as-fraction-of-gross is correct on a fixture where costs consume a known share
- [ ] Capacity estimate scales sensibly: doubling ADV in the fixture roughly doubles capacity
- [ ] Degenerate cases (zero trades, zero volatility, short window) return sentinels, not errors
- [ ] `metrics.json` from an older schema version still loads

## Tests

`tests/golden/test_metrics.py` with a 250-day fixture equity curve and blotter whose every metric
is hand-computed in a committed spreadsheet-style CSV.

## Traps

- Annualising a Sharpe from weekly returns by multiplying by √52 when the strategy rebalances
  weekly but holds for three weeks overstates it. Compute from daily returns of the equity curve.
- Turnover has several definitions. Pick one (recommendation: one-way traded value divided by
  average NAV, annualised), document it, and use it consistently — the gate has a threshold on it.
- Capacity at 50k THB will look enormous and therefore uninteresting. Report it anyway: it is the
  number that decides whether a strategy still works at 200k, which is the relevant question if the
  account grows.

## Config touched

`config/base.yaml`: `metrics.risk_free_rate`, `metrics.trading_days_per_year`,
`metrics.turnover_definition`.
