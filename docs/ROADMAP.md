# Roadmap — sequencing and dependencies

Companion to [VERSIONS.md](VERSIONS.md) (what each version must do) and
[tasks/README.md](tasks/README.md) (the task index).
This document answers: *what do I build next, and what can run in parallel?*

## 1. Dependency graph

```
            ┌────────────────────────────────────────────────┐
 v0.1       │ A1 scaffold → A2 config → A3 CLI               │
            └───────┬────────────────────────────────────────┘
                    │
        ┌───────────┴────────────┐
        ▼                        ▼
   C1 store schema        B1 prices ─┐
        │                 B2 sec master ─┤  (parallel, after A2)
        ▼                 B3 corp actions┤
   C2 as_of layer ◄───────B4 flows ──────┤
        │                 B5 calendar ───┘
        ├──► C3 quality checks
        └──► C4 universe builder
                    │
 v0.2               ▼
        ┌───────────────────────┬──────────────────────┐
        ▼                       ▼                      ▼
   D1 feature framework   E1 cost model         E2 market rules
        │                       └──────────┬───────────┘
        ├──► D2 price features             │
        ├──► D3 flow features              ▼
        └──► D4 strategy spec        E4 execution sim
                    │                      │
                    └──────────┬───────────┘
                               ▼
                    F1 risk engine ──► F2 portfolio construction
                               │
                               ▼
                    E3 backtest core ──► E5 ledger ──► E6 reference strategy
                               │
 v1.0                          ▼
              H1 metrics ──► G1 splits ──► G3 robustness ──► G4 gate
                    │            └──► G2 overfit stats ───────┘
                    └──► H2 tearsheet ──► H3 run comparison
                               │
 v1.1                          ▼
              B6 fundamentals ─┬─► D5 fundamental features
              B7 announcements ─┴─► D6 governance red flags
              B8 index/short data ──► D7 event study
                               │
 v2.0                          ▼
              I1 daily runner ──► I2 paper portfolio ──► I3 order sheet
                                        └──► I4 fill entry ──► I5 scheduling
                               │
 v2.1                          ▼
              J1 live-vs-backtest ── J2 risk monitor ── J3 alerts ── J4 digest
                               │
 v3.0                          ▼
              K1 broker adapter ─► K2 approval gate ─► K3 lifecycle
                                        └─► K4 reconciliation ─► K5 kill switch
 v3.1         L1 filing reader ─► L2 governance LLM ─► L3 sentiment ─► L4 infra
 v4.0         M multi-strategy allocation
```

## 2. Critical path to v1.0

The shortest sequence that produces a defensible verdict. Everything else is parallel work.

`A1 → A2 → C1 → C2 → B1 → C4 → D1 → E1 → E2 → F1 → F2 → E3 → E5 → H1 → G1 → G3 → G4`

If you are one developer and want a working system fastest, build exactly this list in order,
then backfill B2–B5, D2–D4, E4, E6, G2, H2, H3.

**Do not shortcut C1/C2.** Every look-ahead bug you would otherwise discover in month six is
prevented here, and retrofitting bitemporality into a populated store is a rewrite.

## 3. Parallelisation

| Wave | Can run at the same time | Needs |
|---|---|---|
| 1 | A1 | — |
| 2 | A2, A3 | A1 |
| 3 | C1, B1, B2, B3, B4, B5 | A2 (source adapters are independent of each other) |
| 4 | C2, C3 | C1 + at least B1 |
| 5 | C4, D1, E1, E2 | C2 (E1/E2 need only A2, so they can start in wave 3) |
| 6 | D2, D3, D4, E4, F1 | D1 / E1 / E2 |
| 7 | F2, E5 | F1 |
| 8 | E3, H1 | F2, E5 |
| 9 | E6, G1, H2 | E3, H1 |
| 10 | G2, G3, H3 | G1 |
| 11 | G4 | G2, G3 |

E1 (cost model) and E2 (market rules) have no dependency beyond config and are the best
candidates for a second developer to start on day one — they are also the highest-value
components to get exactly right.

## 4. Suggested build order for a solo developer

| Week | Focus | Deliverable at the end of the week |
|---|---|---|
| 1 | A1, A2, A3, C1 | `mqf --help` works; empty store creates and migrates |
| 2 | B1, B2, C2 | Prices for the full universe queryable via `as_of()`, adjusted correctly |
| 3 | B3, B4, B5, C3, C4 | `mqf data refresh` + `mqf data verify` green; **v0.1 done** |
| 4 | E1, E2, D1 | Golden cost tests pass; feature framework with a leakage test |
| 5 | D2, D4, F1, F2 | Target weights become board-lot orders that respect every risk rule |
| 6 | E3, E4, E5, E6 | Reference strategy backtests end to end; **v0.2 done** |
| 7 | H1, H2, G1 | Tearsheet from a run; IS/OOS and walk-forward working |
| 8 | G2, G3, G4, D3, H3 | Overfit strategy rejected by the gate; **v1.0 done** |

## 5. Decision points

Checkpoints where the plan should be re-examined rather than followed.

| After | Question | If the answer is bad |
|---|---|---|
| Week 2 | Is the price data complete enough, and does it include delisted names? | If no delisted history is obtainable, the survivorship delta (V10-08) becomes a *known unquantified* bias — record it in the PRD assumptions and treat every backtest result as an upper bound |
| Week 4 | Does the cost model reconcile to a real broker confirmation? | Stop and fix. Every downstream number depends on this, and a wrong cost model produces confident false positives |
| Week 6 | Does the reference strategy's backtest look plausible against a hand-checked sample of trades? | Do not proceed to validation on an engine you do not trust |
| Week 8 | Does the gate reject the deliberately overfit strategy? | The gate is not doing its job; tighten thresholds before testing any real idea |
| v1.0 + 3 ideas | Has anything passed the gate? | If nothing passes, that is a **valid and useful result** — it means the market is efficient at this cost level, and the honest response is to reconsider the approach, not to loosen the gate |

That last row matters most. The gate exists to be allowed to say no.

## 6. What is deliberately deferred and why

| Deferred | Until | Reason |
|---|---|---|
| Any broker API code | v3.0 | Bugs cost money. No credential path exists in v1 by design (NFR6) |
| LLM components | v3.1 | Needs a statistical harness to check its output against, or it just produces fluent narratives |
| Web dashboard | not planned | CLI plus generated HTML reports cover a single operator; a UI is cost before there is anything worth looking at |
| Portfolio optimiser (MVO etc.) | v4.0 | With 8–15 board-lot positions at 50k THB, lot granularity dominates any optimiser's precision |
| Intraday data | not planned | Explicitly out of the strategy space (PRD §6) |
| Multi-strategy allocation | v4.0 | Needs at least two strategies that survived the gate |

## 7. Definition of done (any task)

A task is complete when all of the following hold:

- [ ] Code merged with type hints; `mypy --strict` clean on the touched package
- [ ] Unit tests for the stated acceptance criteria, including the failure cases
- [ ] Golden tests where a constant or formula is involved (costs, lots, ticks, bands)
- [ ] Docstring on every public function naming its data source and any assumption
- [ ] The task's acceptance criteria checked off in the task file itself
- [ ] `ruff` and `import-linter` contracts pass
- [ ] Any new config key documented in the relevant `config/*.yaml` with a source and a date
