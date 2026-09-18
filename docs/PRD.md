# PRD — Micro Quant Firm (SET / Thai Equities)

| Field | Value |
|---|---|
| Document owner | Methasit |
| Status | Draft v1.0 |
| Last updated | 2026-09-17 |
| Source | [requirement.md](../requirement.md) |
| Related | [ARCHITECTURE.md](ARCHITECTURE.md) · [DATA-MODEL.md](DATA-MODEL.md) · [VERSIONS.md](VERSIONS.md) · [ROADMAP.md](ROADMAP.md) · [tasks/](tasks/) |

> **Disclaimer.** This is a technical product specification, not financial or legal advice.
> Operating a trading business in Thailand has SEC Thailand implications. The system as
> specified is for trading the operator's own capital only.

---

## 1. Summary

A single-operator quantitative research and execution loop for Thai equities (SET/mai),
sized for **~50,000 THB** of working capital. The product is *the process*, not the capital:
a disciplined pipeline that turns hypotheses into statistically validated, cost-aware,
risk-capped trading decisions, and then measures whether live results match the backtest.

**v1 (this PRD's committed scope) ships the research half of that loop**: data intake,
a point-in-time database, a cost-accurate backtest engine, hard-coded risk/sizing rules,
and an anti-overfitting validation gauntlet that decides whether a strategy is allowed to
graduate. No live orders and no LLM components in v1.

Later versions are specified in detail in [VERSIONS.md](VERSIONS.md).

## 2. Problem statement

A retail quant at 50k THB faces three problems that off-the-shelf tools do not solve:

1. **Backtests lie.** Free Thai data is patchy, restated, and survivorship-biased. Without a
   point-in-time store, every backtest is optimistic and the operator cannot tell by how much.
2. **Costs dominate.** A ~0.3–0.5% round trip, 100-share board lots, and minimum commissions
   make many published strategies negative-expectancy at this account size. Standard backtesters
   model costs as a flat bps figure and hide this.
3. **Overfitting is undetectable by eye.** One person testing many ideas on one small market will
   find spurious edges. Nothing stops promotion of a lucky strategy unless a gate does.

## 3. Goals and non-goals

### Goals (v1)

| ID | Goal | Measured by |
|---|---|---|
| G1 | No look-ahead bias is structurally possible | Every fundamental/announcement query goes through the `as_of()` layer; leakage test suite passes |
| G2 | Backtest costs match a real SET retail account within tolerance | Cost model reconciles to a hand-computed broker confirmation to ±1 THB on a 20-trade sample |
| G3 | A strategy cannot be promoted without surviving the gauntlet | Promotion is code-gated, not human-gated; gate emits a signed report |
| G4 | A new hypothesis goes from idea to verdict in under one day of work | Time from writing a `StrategySpec` to a gauntlet report |
| G5 | Results are reproducible | Same spec + same data snapshot hash produces byte-identical metrics |

### Non-goals (explicitly out of scope for v1)

- Live order placement, broker API integration, real money movement.
- Any LLM/NLP component (Thai filing reading, news sentiment, LLM hypothesis generation).
- Short selling, margin, derivatives, TFEX, crypto, FX.
- Intraday/tick data, HFT, or any latency-sensitive strategy.
- Multi-user, auth, hosted web app, or mobile.
- Portfolio optimisation beyond rule-based sizing (no MVO/Black-Litterman in v1).

## 4. Users

| Persona | Description | Needs from the system |
|---|---|---|
| **Operator (primary)** | The single quant/dev/trader. Writes hypotheses, runs backtests, makes the final call. | Fast iteration, honest metrics, a gate they cannot casually override |
| **Developer** | Same person wearing a build hat, or a hired dev picking up a task file cold. | Clear component boundaries, typed interfaces, runnable tests |
| **Future reviewer** | Someone auditing why a strategy was trusted (could be the operator in 12 months). | Immutable run artifacts, data snapshot hashes, gauntlet reports |

## 5. Design constraints (these dictate the architecture)

These come from the account size and SET market structure. They are **requirements, not context** —
components that ignore them are wrong.

| ID | Constraint | Consequence for the build |
|---|---|---|
| C1 | Round-trip cost ≈ 0.3–0.5% (commission 0.15–0.25%/side + SET trading fee 0.005% + TSD clearing fee 0.001% + regulatory fee 0.001%, VAT 7% on commission) | Cost model is a first-class component, not a parameter. Turnover is a constrained metric. |
| C2 | Board lot = 100 shares | Position sizing is integer-lot; a 30 THB stock costs 3,000 THB/lot. Fractional sizing is a bug. |
| C3 | ~50,000 THB capital means 8–15 positions max before lot granularity dominates | Portfolio construction must handle lumpy residual cash and reject un-buyable weights. |
| C4 | No retail shorting at this size (post-2023 reforms restrict short selling to SET100; SBL has minimums) | Engine is **long-only**. No short leg anywhere in the data model or ledger. |
| C5 | No meaningful leverage (cash account) | Gross exposure ≤ 100%. No borrow, no margin interest model. |
| C6 | SET price limits: ±30% daily ceiling/floor, plus a post-2023 dynamic price band halting a stock at 10% from last price | Execution simulator must reject or queue fills outside bands, and model halts. |
| C7 | SET rules changed materially in 2023–24 (short-sell curbs, HFT registration, dynamic bands) | Backtests must be segmentable by **regime**; a single 2015–2026 Sharpe is not a valid statistic. |
| C8 | Free Thai data is survivorship-biased and patchy | Data quality checks and an explicit delisted-securities policy are v1 scope, not cleanup later. |

## 6. Where the edge is expected to live

Recorded here so features are built against a thesis, not scraped at random.

| Thesis | Rationale | v1 data dependency |
|---|---|---|
| **Foreign-flow regimes** | SET publishes daily investor-type flows (foreign/institutional/retail/prop). Persistent foreign net-selling has driven multi-month index moves. Public but under-exploited by retail. | B4 investor flows |
| **Governance / fraud avoidance** | SET has had real blow-ups (Stark Corp, Energy Absolute, More Corporation). With 8–15 names, one zero is catastrophic. Negative-alpha avoidance is alpha. | B6 fundamentals, B7 announcements (rule-based screen in v1) |
| **Retail overreaction / mean reversion in liquid mid-caps** | SET is retail-heavy and narrative-driven; sentiment swings overshoot. | B1 prices |
| **Calendar events (dividends, index rebalance, earnings drift)** | Known in advance, low turnover, fits a slow firm and dodges cost drag. | B3 corporate actions, B6 fundamentals |

**Explicitly rejected:** anything speed-based. Program trading is roughly 30–35% of SET turnover
and registered HFT participants will win every microsecond race.

## 7. System overview

```
 [1] DATA INTAKE         →  prices, corp actions, fundamentals,
                            investor flows, announcements
        ↓
 [2] POINT-IN-TIME STORE →  bitemporal DuckDB/Parquet; as_of() is the only read path
        ↓
 [3] FEATURES & SIGNALS  →  typed feature library, no forward-looking windows
        ↓
 [4] BACKTEST ENGINE     →  daily bars, board-lot aware, full SET cost & rules model
        ↓
 [5] RISK & SIZING       →  hard-coded caps, never judgment-based
        ↓
 [6] VALIDATION GATE     →  OOS, walk-forward, PBO, deflated Sharpe, cost stress,
                            regime split → PASS/FAIL promotion verdict
        ↓
 [7] REPORTING           →  reproducible run artifact + HTML/MD tearsheet
```

Layers 8–10 (paper trading, monitoring, live execution) are specified in
[VERSIONS.md](VERSIONS.md) for v2/v3 and are deliberately not built in v1.

See [ARCHITECTURE.md](ARCHITECTURE.md) for module boundaries and interfaces.

## 8. Functional requirements (v1)

### 8.1 Data intake (FR-D)

| ID | Requirement | Priority |
|---|---|---|
| FR-D1 | Ingest EOD OHLCV plus traded value for all SET/mai listed securities, incrementally and idempotently | P0 |
| FR-D2 | Maintain a security master: symbol, name, board, sector/industry, listing and **delisting** dates, index membership history (SET50/SET100) | P0 |
| FR-D3 | Ingest corporate actions (dividends, splits, rights, par changes) and store them as events; never store pre-adjusted prices only | P0 |
| FR-D4 | Ingest daily investor-type flow data (foreign / institution / proprietary / local retail; buy, sell, net value) | P0 |
| FR-D5 | Ingest quarterly and annual fundamentals with both `period_end` and `first_known_at` timestamps | P1 |
| FR-D6 | Ingest SET announcement/filing metadata (symbol, timestamp, category, title, URL) and raw text where available | P1 |
| FR-D7 | Every ingest run writes an immutable raw snapshot to the Parquet lake before transformation | P0 |
| FR-D8 | Ingest is restartable: a crashed run leaves the store in a valid state | P0 |

### 8.2 Point-in-time store (FR-P)

| ID | Requirement | Priority |
|---|---|---|
| FR-P1 | Every fact table carries `knowledge_date` (when the system could have known the row) in addition to its event or period date | P0 |
| FR-P2 | All research reads go through an `as_of(date)` API filtering `knowledge_date <= date`; direct table reads are blocked in research code by lint and test | P0 |
| FR-P3 | Restatements are stored as new rows, never updates in place; history is auditable | P0 |
| FR-P4 | Price adjustment for splits and dividends is computed at query time from the corporate-action table, using only actions known as of the query date | P0 |
| FR-P5 | The store can emit a content hash of any query result set for reproducibility | P1 |

### 8.3 Universe (FR-U)

| ID | Requirement | Priority |
|---|---|---|
| FR-U1 | Universe is computed per trade date from point-in-time data and includes delisted names for their live period | P0 |
| FR-U2 | Universe filters are configurable: min ADV (THB), min price, board, index membership, min listing history | P0 |
| FR-U3 | Universe emits a rejection reason per excluded symbol for auditability | P1 |

### 8.4 Features and signals (FR-F)

| ID | Requirement | Priority |
|---|---|---|
| FR-F1 | Features are declared objects with a name, lookback window, and dependencies; the framework computes them without forward windows | P0 |
| FR-F2 | A leakage test can shift any feature's input forward and assert the output changes only from that date onward | P0 |
| FR-F3 | Library covers returns/momentum, volatility, liquidity (ADV, turnover), mean reversion (z-score vs N-day), flow features, and basic value/quality ratios | P0/P1 |
| FR-F4 | A rule-based governance red-flag screen produces a per-symbol flag set (auditor change, receivables spike, related-party keyword hit, and similar) | P1 |
| FR-F5 | Features are cached by `(feature_id, params, data_snapshot_hash)` | P2 |

### 8.5 Backtest engine (FR-B)

| ID | Requirement | Priority |
|---|---|---|
| FR-B1 | Daily-bar, event-driven, long-only, cash-account simulation | P0 |
| FR-B2 | Orders are sized in whole board lots; residual cash is tracked, never silently rounded | P0 |
| FR-B3 | Full SET cost model: per-side commission (with configurable minimum), SET trading fee, TSD clearing fee, regulatory fee, VAT on commission | P0 |
| FR-B4 | Market rules: tick-size table, ±30% daily band, dynamic band halt, and a no-trade-on-halt rule | P0 |
| FR-B5 | Fill model applies configurable slippage and a volume participation cap; unfilled quantity is carried or cancelled per policy | P0 |
| FR-B6 | Corporate actions are applied to holdings during the simulation (dividends credited net of withholding tax, splits adjust share count) | P1 |
| FR-B7 | Signals computed on day *t* may only execute at day *t+1* open or later (configurable, default t+1 open) | P0 |
| FR-B8 | The engine produces an immutable run artifact: config, data snapshot hash, trade blotter, daily equity curve, and metrics | P0 |

### 8.6 Risk and sizing (FR-R)

Hard-coded rules evaluated by the engine. **No component may bypass these.**

| ID | Requirement | Default | Priority |
|---|---|---|---|
| FR-R1 | Max weight per name | 15% of book | P0 |
| FR-R2 | Max positions | 15 | P0 |
| FR-R3 | Liquidity cap: position value ≤ X% of 20-day ADV | 1% | P0 |
| FR-R4 | Max sector weight | 35% | P1 |
| FR-R5 | Per-name stop rule (fixed %, ATR multiple, or none) | −20% | P1 |
| FR-R6 | Portfolio drawdown kill-switch: flatten and halt new entries beyond threshold | −25% | P1 |
| FR-R7 | Gross exposure ≤ 100%; cash never negative | hard | P0 |
| FR-R8 | Every rejected or resized order is logged with the rule ID that bound it | — | P0 |

### 8.7 Validation gauntlet (FR-V)

A strategy is `CANDIDATE` until it passes; only a `PASS` verdict permits promotion to paper.

| ID | Requirement | Priority |
|---|---|---|
| FR-V1 | In-sample / out-of-sample split with a held-out final period the operator cannot re-run without incrementing a trial counter | P0 |
| FR-V2 | Walk-forward analysis with rolling re-fit windows | P0 |
| FR-V3 | Parameter robustness: performance surface across the parameter neighbourhood; reject knife-edge optima | P0 |
| FR-V4 | Cost stress: strategy must remain positive at 2× modelled costs | P0 |
| FR-V5 | Regime segmentation: separate metrics pre and post the 2024 rule changes; reject if the edge exists in only one regime without a stated reason | P0 |
| FR-V6 | Multiple-testing correction: trial counter per research theme, deflated Sharpe ratio, and probability of backtest overfitting (CSCV/PBO) | P1 |
| FR-V7 | Randomisation baselines: random-entry and shuffled-signal control runs | P1 |
| FR-V8 | Survivorship check: rerun on universe with and without delisted names; report the delta | P1 |
| FR-V9 | Gate emits a machine-readable verdict plus a human-readable report; promotion status is persisted in a strategy registry | P0 |

### 8.8 Reporting (FR-RP)

| ID | Requirement | Priority |
|---|---|---|
| FR-RP1 | Tearsheet: equity curve, drawdown, monthly returns, exposure, turnover, cost drag, trade stats | P0 |
| FR-RP2 | Metrics: CAGR, Sharpe, Sortino, max DD, Calmar, hit rate, avg win/loss, turnover, cost-to-gross ratio, capacity estimate | P0 |
| FR-RP3 | Every report embeds the run ID, config hash, and data snapshot hash | P0 |
| FR-RP4 | Reports are written to `runs/<run_id>/` as Markdown and HTML, no external service required | P1 |

## 9. Non-functional requirements

| ID | Requirement |
|---|---|
| NFR1 | **Stack:** Python 3.11+, DuckDB + Parquet, polars/pandas, pytest, typed with mypy-strict on `src/mqf/`. No server, no cloud dependency. |
| NFR2 | **Reproducibility:** identical spec plus data snapshot produces identical metrics. All randomness seeded and recorded. |
| NFR3 | **Performance:** a 10-year daily backtest over a 300-name universe completes in under 60 s on a laptop. Full data refresh under 10 min. |
| NFR4 | **Footprint:** entire dataset fits in under 20 GB; runs offline once data is fetched. |
| NFR5 | **Testing:** at least 80% line coverage on `backtest/`, `risk/`, `data/store/`; every cost and rule constant has a hand-computed golden test. Enforced in CI as a merge blocker (`--cov-fail-under=80` per package, see `.github/workflows/ci.yml` and `make coverage-gate`) — not just measured and reported. |
| NFR6 | **Safety:** no component in v1 may hold broker credentials or make an authenticated write call to a broker. |
| NFR7 | **Auditability:** run artifacts are append-only; deleting a run is a manual, deliberate act. |
| NFR8 | **Data licence hygiene:** each source records its terms of use and rate limits in the ingest module docstring; ingest respects published rate limits. |

## 10. Success metrics

| Metric | Target for v1 acceptance |
|---|---|
| Leakage test suite | 100% pass, zero known look-ahead paths |
| Cost model reconciliation | within ±1 THB vs hand-computed broker confirmation on 20 trades |
| Backtest runtime | under 60 s for the 10y × 300-name reference run |
| Gauntlet false-promotion check | a deliberately overfit reference strategy is **rejected** by the gate |
| Idea-to-verdict time | under one working day |
| Coverage | at least 80% on critical modules |

## 11. Risks and mitigations

| Risk | Impact | Mitigation | Owner component |
|---|---|---|---|
| Survivorship bias in free data | Backtests optimistic, strategy fails live | Explicit delisted-name ingest plus survivorship delta report (FR-V8) | B2, G3 |
| Cost model wrong, causing false positives | Trades a negative-expectancy strategy | Golden tests vs real confirmations; 2× cost stress gate | E1, G3 |
| Overfitting by the operator | Confident nonsense | Trial counter, PBO/DSR, held-out period with ceremony | G1, G2, G4 |
| Regime change invalidates history | Backtest mixes two markets | Mandatory regime split in the gate | G3 |
| Single-name fraud or blowup | Catastrophic at 8–15 positions | Governance red-flag screen plus per-name cap and stop | D6, F1 |
| Illiquidity: backtest price unattainable | Live slippage destroys edge | ADV participation cap plus liquidity filter in universe | C4, E4, F1 |
| Data source breaks or blocks scraping | Pipeline stalls | Raw snapshot lake means research continues on last good data; source adapters are swappable | B1–B6 |
| Scope creep into live trading too early | Costly bugs with real money | v1 has **no** broker code path (NFR6) | — |

## 12. Assumptions

1. The operator trades their own capital only; no client money, no solicitation.
2. A cash account at a Thai retail broker with internet trading; commission tier and minimum
   commission to be confirmed by the operator and entered into config (E1 ships with documented
   defaults, flagged as unverified).
3. EOD data is sufficient; no intraday data is purchased in v1.
4. Data sources used are permitted for personal research under their terms; the operator confirms
   this before each adapter is switched on.
5. Constants quoted from [requirement.md](../requirement.md) (fees, board lot, price bands,
   tick table) are treated as **defaults requiring verification** against current SET and broker
   publications before any capital is committed. See [E2](tasks/E2-market-rules-engine.md).

## 13. Open questions

| # | Question | Blocks | Needed by | Status |
|---|---|---|---|---|
| Q1 | Which broker, and what is the exact commission tier and minimum commission (per day or per trade)? | Exact cost model calibration | E1 | **Resolved (2026-09-18).** Operator confirmed a Cash Balance account, online internet trading, registered for e-confirmation/e-document delivery: 0.157%/side commission, no minimum fee. `config/costs.yaml` updated (`commission_rate=0.00157`, `commission_min_thb=0`). The broker's other tiers (Cash Collateral/Normal Cash at 0.207%/side; 100/200 THB per-day-per-account minimums for ATS+paper or messenger delivery) do not apply to this account and were not wired in — the per-day minimum basis also remains unsupported by the engine (`run_backtest` raises `UnsupportedCostConfigError` for anything but `per_trade`), moot here since the confirmed tier has no minimum. |
| Q2 | Which EOD price source is authoritative — broker export, SET download, or `yfinance` `.BK`? Does it include delisted names? | Survivorship handling | B1, B2, B8 | **Source resolved; survivorship mitigation policy decided and mechanism built; store now populated with real data via a provisional bootstrap.** `yfinance` is primary (`config/sources.yaml`, B1 decision). Survivorship policy: restrict the universe to point-in-time index constituents (`UniverseConfig.index_member`) rather than the full ever-listed population, since index membership history is verifiable and bounded — see `docs/DATA-LIMITATIONS.md` §1. `AsOfReader.index_membership()` and `ingest_index_membership` (B8, CSV-import, mirrors B2's pattern) now exist and are enforced (`NOT_INDEX_MEMBER` rejection) whenever a preset sets `index_member`. `mqf data refresh --full` is wired end-to-end (was a stub) and, since no security master CSV exists yet, falls back to bootstrapping `dim_security` from `src/mqf/data/fixtures/yfinance_bootstrap_symbols.yaml` (~50 real, currently-listed symbols) via yfinance metadata — `data/mqf.duckdb` now holds real prices (2015-01-01–present), corporate actions, and calendar for these symbols, not just fixtures. See `docs/DATA-LIMITATIONS.md` §1 "Bootstrap fallback". **Still open:** the bootstrap is not a real security master (no listing/delisting dates, no delisted names) and no automated source provides real SET50/SET100 constituent history, so `fact_index_membership` is empty until the operator supplies a CSV (same limitation as delisted names) — `liquid_set` does not use `index_member` yet, and doing so today would exclude every symbol. |
| Q3 | How far back does history need to go? (Proposal: 2015 to present, with 2024 as a regime boundary.) | Backtest window defaults | C1 | **Resolved.** `config/ingest.history_start = 2015-01-01`. Regime boundaries encoded in `config/base.yaml validation.regime_boundaries` as 2020-03-01 (COVID) and 2023-06-01 (SET rule changes) instead of 2024 — a deliberate refinement of the proposal, not the proposal as originally worded. |
| Q4 | Is mai (small-cap board) in the universe, or SET only? | Universe defaults | C4 | **Resolved as a default.** `config/base.yaml universes.liquid_set.boards = ["SET"]` — mai is excluded. Revisit explicitly before including mai; nothing currently exercises that path. |
| Q5 | Dividend withholding tax treatment for the ledger (10% WHT assumed). | Return accuracy | E3 | **Resolved as a default.** `config/base.yaml tax.dividend_withholding_rate = 0.10`, matching the assumption. Not independently verified against current Thai tax rules. |

Q1 (broker tier) is now resolved (2026-09-18); Q2's data gap (real index constituent history) is still open and gates the survivorship story (per code review feedback, 2026-09-18) — until `fact_index_membership` holds real data, `GATE_SURVIVORSHIP` and any index-restricted universe preset are working against an empty set, not a real mitigation. Answers go here as they are resolved; each becomes a config default in `config/`.

## 14. Scope by milestone

| Milestone | Contents | Exit criterion |
|---|---|---|
| **M1 — Foundation & data** | Epics A, B, C | `mqf data refresh` builds the store; leakage and quality tests pass |
| **M2 — Backtest core** | Epics D, E, F | Reference strategy backtests end to end with correct costs and lots |
| **M3 — Validation & reporting** | Epics G, H | Overfit reference strategy is rejected; tearsheet produced; **v1 done** |
| **M4 — Paper loop (v2)** | Epics I, J | Daily signals plus manual order sheet plus live-vs-backtest tracking |
| **M5 — Automation & LLM (v3)** | Epics K, L | Broker adapter with approval gate; Thai filing reader |

Version-by-version requirement detail: [VERSIONS.md](VERSIONS.md).
Task-level breakdown: [tasks/README.md](tasks/README.md).
Sequencing and dependency graph: [ROADMAP.md](ROADMAP.md).
