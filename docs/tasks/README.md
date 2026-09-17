# Task index

One file per task. Each is written to be picked up **cold**: it states its own context, its
interface, its acceptance criteria, and the traps specific to Thai market data.

Read first: [PRD.md](../PRD.md) → [ARCHITECTURE.md](../ARCHITECTURE.md) →
[VERSIONS.md](../VERSIONS.md) → [ROADMAP.md](../ROADMAP.md) → your task file.

Size key: **S** ≈ half a day · **M** ≈ 1–2 days · **L** ≈ 3–5 days.

## Epic A — Foundation (v0.1)

| ID | Task | Size | Depends on |
|---|---|---|---|
| [A1](A1-repo-scaffold.md) | Repo scaffold, tooling, CI | S | — |
| [A2](A2-config-system.md) | Typed config system and config hashing | M | A1 |
| [A3](A3-cli-skeleton.md) | `mqf` CLI skeleton | S | A1, A2 |

## Epic B — Data intake (v0.1, extended in v1.1)

| ID | Task | Size | Depends on |
|---|---|---|---|
| [B1](B1-ingest-eod-prices.md) | EOD price ingest | L | A2, C1 |
| [B2](B2-security-master.md) | Security master incl. delisted names | M | A2, C1 |
| [B3](B3-corporate-actions.md) | Corporate action ingest | M | A2, C1 |
| [B4](B4-investor-flows.md) | Investor-type flow ingest | M | A2, C1 |
| [B5](B5-trading-calendar.md) | Trading calendar | S | A2, C1 |
| [B6–B8](V11-research-depth.md) | Fundamentals, announcements, index membership *(v1.1)* | L | C2 |

## Epic C — Store and universe (v0.1)

| ID | Task | Size | Depends on |
|---|---|---|---|
| [C1](C1-pit-store-schema.md) | Bitemporal DuckDB schema and migrations | M | A2 |
| [C2](C2-asof-query-layer.md) | `as_of()` query layer and price adjustment | L | C1, B1, B3 |
| [C3](C3-data-quality-checks.md) | Data quality and reconciliation suite | M | C2 |
| [C4](C4-universe-builder.md) | Universe builder | M | C2 |

## Epic D — Features and strategy definition (v0.2)

| ID | Task | Size | Depends on |
|---|---|---|---|
| [D1](D1-feature-framework.md) | Feature framework and leakage harness | L | C2 |
| [D2](D2-price-volume-features.md) | Price/volume feature library | M | D1 |
| [D3](D3-flow-features.md) | Investor-flow feature library | M | D1, B4 |
| [D4](D4-strategy-spec.md) | `StrategySpec` format and loader | M | D1, A2 |
| [D5–D7](V11-research-depth.md) | Fundamental features, governance flags, event study *(v1.1)* | L | D1, B6 |

## Epic E — Market model and backtest engine (v0.2)

| ID | Task | Size | Depends on |
|---|---|---|---|
| [E1](E1-cost-model.md) | SET cost model | M | A2 |
| [E2](E2-market-rules-engine.md) | Board lots, ticks, price bands, halts | M | A2, B5 |
| [E3](E3-backtest-core.md) | Backtest event loop and run artifacts | L | D4, F2, E5 |
| [E4](E4-execution-simulator.md) | Fill model, slippage, participation cap | M | E1, E2 |
| [E5](E5-ledger-and-accounting.md) | Cash/position ledger, dividends, splits | M | E1, B3 |
| [E6](E6-reference-strategy.md) | Reference strategy regression fixture | S | E3 |

## Epic F — Risk and portfolio construction (v0.2)

| ID | Task | Size | Depends on |
|---|---|---|---|
| [F1](F1-risk-rules-engine.md) | Hard-coded risk rule engine | M | A2, E2 |
| [F2](F2-portfolio-construction.md) | Target weights to board-lot orders | M | F1, E2 |

## Epic G — Validation gauntlet (v1.0)

| ID | Task | Size | Depends on |
|---|---|---|---|
| [G1](G1-validation-splits.md) | IS/OOS, embargo, walk-forward | L | E3, H1 |
| [G2](G2-overfit-statistics.md) | Deflated Sharpe, PBO, trial counter | L | G1 |
| [G3](G3-robustness-suite.md) | Parameter, cost, regime, survivorship, randomisation tests | L | G1 |
| [G4](G4-strategy-registry-gate.md) | Promotion gate and strategy registry | M | G2, G3 |

## Epic H — Reporting (v1.0)

| ID | Task | Size | Depends on |
|---|---|---|---|
| [H1](H1-metrics-library.md) | Performance and cost metrics | M | E3 |
| [H2](H2-tearsheet-reporting.md) | Markdown/HTML tearsheet | M | H1 |
| [H3](H3-run-comparison.md) | Run diffing | S | H1 |

## Later versions

| Epic | File | Version |
|---|---|---|
| v1.1 depth | [V11-research-depth.md](V11-research-depth.md) | v1.1 |
| I — Paper loop | [I-paper-loop.md](I-paper-loop.md) | v2.0 |
| J — Monitoring | [J-monitoring.md](J-monitoring.md) | v2.1 |
| K — Live execution | [K-live-execution.md](K-live-execution.md) | v3.0 |
| L — LLM layer | [L-llm-layer.md](L-llm-layer.md) | v3.1 |

## Task file template

```markdown
# <ID> — <Title>
**Version** · **Epic** · **Size** · **Depends on** · **Blocks**
## Objective
## Why it matters
## Scope — in / out
## Interface
## Detailed requirements
## Acceptance criteria
## Tests
## Traps
## Config touched
```
