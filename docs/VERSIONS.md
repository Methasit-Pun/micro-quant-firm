# Version plan — requirements per release

Companion to [PRD.md](PRD.md). The PRD specifies **v1** in full; this document specifies every
release from v0.1 through v4.0 with its own goal, requirements, acceptance criteria, and explicit
exclusions, so each version can be scoped, built, and signed off on its own.

**Reading order for a developer:** find your version below → read its requirement table →
open the linked task files in [tasks/](tasks/) → build.

---

## Version map

| Version | Name | Theme | Epics | Est. | Gate to next version |
|---|---|---|---|---|---|
| **v0.1** | Foundation & Data | Get trustworthy point-in-time data on disk | A, B, C | ~3 wks | Store rebuilds from lake; leakage + quality tests green |
| **v0.2** | Backtest Core | Simulate a strategy with real SET costs and lots | D, E, F | ~3 wks | Golden cost tests pass; reference strategy runs end to end |
| **v1.0** | Research Platform | Decide honestly whether an edge is real | G, H | ~2 wks | Overfit reference strategy is **rejected** by the gate |
| **v1.1** | Research Depth | More data, more features, governance screen | B6–B8, D5–D7 | ~2 wks | Three real hypotheses tested through the gate |
| **v2.0** | Paper Loop | Daily signals and a manual order sheet | I | ~2 wks | 20 consecutive trading days of paper fills recorded |
| **v2.1** | Monitoring | Know when live diverges from backtest | J | ~1.5 wks | Divergence alert fires on an injected drift |
| **v3.0** | Assisted Live | Broker API with a human approval gate | K | ~3 wks | 10 real orders placed, each approved, reconciled to the ledger |
| **v3.1** | LLM Research Layer | Thai filings and news read at volume | L | ~3 wks | Red-flag screen beats the v1.1 rule-based baseline on a labelled set |
| **v4.0** | Scale | Multiple strategies, more capital, allocation | M | ~3 wks | Two strategies running with an allocation policy |

Estimates assume one developer, part time. They are for sequencing, not commitment.

---

## v0.1 — Foundation & Data

**Goal.** A point-in-time store that can be rebuilt from raw snapshots, with data quality
measured rather than assumed. Nothing in this version produces a trading signal, and that is
deliberate: every later version inherits these bugs if they are not caught here.

### Requirements

| ID | Requirement | Task | Priority |
|---|---|---|---|
| V01-01 | Repo scaffold: `src/mqf` package, pyproject, pytest, ruff, mypy-strict, pre-commit, CI workflow | [A1](tasks/A1-repo-scaffold.md) | P0 |
| V01-02 | Typed config loading from `config/*.yaml` with pydantic validation and a `config_hash` | [A2](tasks/A2-config-system.md) | P0 |
| V01-03 | `mqf` CLI skeleton with `data`, `universe`, `features`, `backtest`, `validate`, `report` groups | [A3](tasks/A3-cli-skeleton.md) | P0 |
| V01-04 | EOD price ingest for all listed SET/mai securities, incremental and idempotent | [B1](tasks/B1-ingest-eod-prices.md) | P0 |
| V01-05 | Security master ingest **including delisted names and delisting dates** | [B2](tasks/B2-security-master.md) | P0 |
| V01-06 | Corporate action ingest (cash/stock dividends, splits, rights, par changes) | [B3](tasks/B3-corporate-actions.md) | P0 |
| V01-07 | Daily investor-type flow ingest (foreign/institution/prop/retail) | [B4](tasks/B4-investor-flows.md) | P0 |
| V01-08 | Trading calendar ingest with SET holidays and half sessions | [B5](tasks/B5-trading-calendar.md) | P0 |
| V01-09 | Bitemporal DuckDB schema with migrations, per [DATA-MODEL.md](DATA-MODEL.md) | [C1](tasks/C1-pit-store-schema.md) | P0 |
| V01-10 | `as_of()` query layer; query-time price adjustment from corporate actions | [C2](tasks/C2-asof-query-layer.md) | P0 |
| V01-11 | Data quality suite: gaps, outliers, negative/zero prices, duplicate keys, stale symbols, estimated-knowledge-date report | [C3](tasks/C3-data-quality-checks.md) | P0 |
| V01-12 | Universe builder with configurable filters and per-symbol rejection reasons | [C4](tasks/C4-universe-builder.md) | P0 |
| V01-13 | Snapshot hashing and `meta_snapshot` bookkeeping | [C1](tasks/C1-pit-store-schema.md) | P1 |
| V01-14 | Import-linter contract plus test forbidding non-`as_of` reads outside `data/store/` | [C2](tasks/C2-asof-query-layer.md) | P0 |

### Acceptance criteria

1. `mqf data refresh --source all` on an empty machine builds the store from scratch.
2. Dropping `mqf.duckdb` and rebuilding from `data/raw/` reproduces an identical `snapshot_hash`.
3. `mqf data verify` emits a quality report; every P0 check is green or explicitly waived in
   `config/quality_waivers.yaml` with a reason.
4. Leakage test: a fundamental row with `knowledge_date = 2021-05-15` is invisible to
   `as_of(2021-05-14)` and visible at `as_of(2021-05-15)`.
5. Split test: a 2-for-1 split announced 2020-03-01, ex 2020-04-01 leaves `as_of(2020-02-28)`
   prices unadjusted and `as_of(2020-04-02)` prices adjusted.
6. Delisted-name test: a name delisted in 2019 appears in `build_universe(date(2018,6,1))`.

### Out of scope for v0.1

Fundamentals and announcements ingest (v1.1), any feature computation, any backtest.

---

## v0.2 — Backtest Core

**Goal.** Run a strategy specification over history and get a blotter and equity curve that a
real broker statement would recognise. Accuracy of **costs and lots** is the whole point of this
version; a fast but inaccurate engine is worse than no engine.

### Requirements

| ID | Requirement | Task | Priority |
|---|---|---|---|
| V02-01 | Feature framework: declared features, dependency resolution, panel computation, leakage test harness | [D1](tasks/D1-feature-framework.md) | P0 |
| V02-02 | Price/volume feature library: momentum, reversal z-score, volatility, ATR, ADV, turnover | [D2](tasks/D2-price-volume-features.md) | P0 |
| V02-03 | Flow feature library: foreign net flow streaks, rolling z-scores, regime flags | [D3](tasks/D3-flow-features.md) | P1 |
| V02-04 | SET cost model: commission with minimum, trading fee, clearing fee, regulatory fee, VAT on commission | [E1](tasks/E1-cost-model.md) | P0 |
| V02-05 | Market rules engine: board lots, tick table, ±30% band, dynamic band halt, calendar | [E2](tasks/E2-market-rules-engine.md) | P0 |
| V02-06 | Backtest event loop with t+1 execution default and immutable run artifacts | [E3](tasks/E3-backtest-core.md) | P0 |
| V02-07 | Execution simulator: slippage model, ADV participation cap, partial fills, halt handling | [E4](tasks/E4-execution-simulator.md) | P0 |
| V02-08 | Ledger: cash, positions, dividends net of withholding tax, split handling, full blotter | [E5](tasks/E5-ledger-and-accounting.md) | P0 |
| V02-09 | Risk engine with the FR-R rule set, rule IDs on every resize or rejection | [F1](tasks/F1-risk-rules-engine.md) | P0 |
| V02-10 | Portfolio construction: target weights to board-lot integer orders, cash-aware, residual handling | [F2](tasks/F2-portfolio-construction.md) | P0 |
| V02-11 | `StrategySpec` YAML format, loader, and validation | [D4](tasks/D4-strategy-spec.md) | P0 |
| V02-12 | Reference strategy implemented against the spec format, used as a regression fixture | [E6](tasks/E6-reference-strategy.md) | P1 |

### Acceptance criteria

1. **Golden cost test:** a hand-computed buy of 1,000 shares at 34.50 THB reconciles to the
   engine's `CostBreakdown` to within 0.01 THB, line item by line item.
2. **Board-lot test:** with 50,000 THB and a target weight of 15% on a 312 THB stock, the engine
   orders 100 shares (1 lot), not 24 shares, and books the residual as cash.
3. **Minimum commission test:** a 2,000 THB order pays the configured minimum commission, and the
   engine flags the trade as below the economic minimum size.
4. **Band test:** an order priced above the ceiling is rejected with the rule ID recorded.
5. **Halt test:** no fill occurs on a day where `is_halted = true`.
6. **Determinism:** two runs of the same spec on the same snapshot produce identical `run_id`
   inputs and byte-identical metrics.
7. **Performance:** reference run (10 years, 300 names) completes in under 60 s.
8. **No short leg:** an attempt to size a negative position raises, and no code path can write a
   negative share count to the ledger.

### Out of scope for v0.2

Any statistical validation, tearsheets beyond raw metrics, walk-forward machinery.

---

## v1.0 — Research Platform *(first complete release)*

**Goal.** Turn a backtest into a defensible verdict. This version exists to stop the operator
from trading a lucky curve. Its most important test is that it **rejects** a strategy the
operator wants to believe in.

### Requirements

| ID | Requirement | Task | Priority |
|---|---|---|---|
| V10-01 | Split machinery: in-sample/out-of-sample, embargo period, held-out final window | [G1](tasks/G1-validation-splits.md) | P0 |
| V10-02 | Walk-forward analysis with rolling re-fit and an aggregated out-of-sample curve | [G1](tasks/G1-validation-splits.md) | P0 |
| V10-03 | Parameter robustness surface over `param_grid`; knife-edge detection | [G3](tasks/G3-robustness-suite.md) | P0 |
| V10-04 | Cost stress runs at 1×, 2×, 3× modelled costs | [G3](tasks/G3-robustness-suite.md) | P0 |
| V10-05 | Regime segmentation with configurable boundaries (default: 2024 rule change) | [G3](tasks/G3-robustness-suite.md) | P0 |
| V10-06 | Deflated Sharpe ratio and PBO via CSCV; per-theme trial counter persisted across sessions | [G2](tasks/G2-overfit-statistics.md) | P1 |
| V10-07 | Randomisation baselines: random entry, shuffled signal, and a buy-and-hold SET benchmark | [G3](tasks/G3-robustness-suite.md) | P1 |
| V10-08 | Survivorship delta: same run with and without delisted names, difference reported | [G3](tasks/G3-robustness-suite.md) | P1 |
| V10-09 | Gate: aggregates checks into PASS/FAIL, persists to the strategy registry, blocks promotion on FAIL | [G4](tasks/G4-strategy-registry-gate.md) | P0 |
| V10-10 | Metrics module: CAGR, Sharpe, Sortino, Calmar, max DD, hit rate, turnover, cost drag, capacity | [H1](tasks/H1-metrics-library.md) | P0 |
| V10-11 | Tearsheet: Markdown + self-contained HTML with equity curve, drawdown, monthly table, exposure, cost breakdown | [H2](tasks/H2-tearsheet-reporting.md) | P0 |
| V10-12 | Run comparison: `mqf backtest compare` diffs two runs' metrics and configs | [H3](tasks/H3-run-comparison.md) | P2 |
| V10-13 | Research log: every gauntlet run appends to an append-only research journal | [G4](tasks/G4-strategy-registry-gate.md) | P1 |

### Acceptance criteria

1. **The falsification test.** A deliberately overfit strategy (parameters tuned on the full
   sample, e.g. "buy on the 3 best-performing weekdays") receives `FAIL`, and the report names
   which checks failed and why.
2. A genuinely simple strategy (equal-weight SET50 monthly rebalance) receives a report whose
   numbers the operator can reconcile by hand from the equity curve.
3. Re-running the held-out window increments `trials_used` and the increment is visible in the
   report — using the holdout twice is possible but never silent.
4. Every tearsheet embeds `run_id`, `config_hash`, `data_snapshot_hash`.
5. Gauntlet for the reference strategy completes in under 15 minutes.

### Out of scope for v1.0

Live or paper trading, signal generation for today, any broker interaction, any LLM component.

### v1.0 release definition of done

- [ ] All v0.1, v0.2, v1.0 acceptance criteria pass in CI
- [ ] Coverage at least 80% on `backtest/`, `risk/`, `data/store/`, `market/`
- [ ] `README.md` documents install, data refresh, first backtest, first gauntlet
- [ ] Open questions Q1–Q5 in the PRD are answered and encoded as config defaults
      (Q3/Q4/Q5 have encoded defaults; Q1 broker tier and Q2 delisted-name coverage
      are still genuinely open — see docs/PRD.md §13)
- [ ] One real hypothesis has been taken end to end, pass or fail

---

## v1.1 — Research Depth

**Goal.** Broaden what the research platform can see. v1.0 proved the machinery; v1.1 feeds it.

### Requirements

| ID | Requirement | Task | Priority |
|---|---|---|---|
| V11-01 | Fundamentals ingest with `first_known_at`, restatement rows, and estimated-knowledge-date flagging | [B6](tasks/V11-research-depth.md) | P0 |
| V11-02 | SET announcement metadata ingest plus raw text capture to the lake | [B7](tasks/V11-research-depth.md) | P0 |
| V11-03 | Index membership history ingest (SET50/SET100), used by universe filters and rebalance studies | [B8](tasks/V11-research-depth.md) | P1 |
| V11-04 | Short-sale and program-trade data ingest for regime context | [B8](tasks/V11-research-depth.md) | P2 |
| V11-05 | Value/quality feature library: P/E, P/B, EV/EBITDA, ROE, accruals, leverage, all point-in-time | [D5](tasks/V11-research-depth.md) | P1 |
| V11-06 | **Rule-based** governance red-flag screen: auditor change, receivables/revenue divergence, related-party keyword hits, repeated late filing, sudden CFO departure | [D6](tasks/V11-research-depth.md) | P1 |
| V11-07 | Event-study utility: cumulative abnormal return around a dated event, with significance | [D7](tasks/V11-research-depth.md) | P1 |
| V11-08 | Feature cache keyed by `(feature_id, params, snapshot_hash)` | [D1](tasks/D1-feature-framework.md) | P2 |

### Acceptance criteria

1. Fundamentals for a known restated company show both the original and the restatement, and a
   backtest standing between the two dates sees only the original.
2. The governance screen flags STARK Corp before its collapse using only data with
   `knowledge_date` prior to the collapse. *(This is the single most valuable test in the project;
   if the rules cannot do it, say so in the report rather than tuning until they can.)*
3. Event-study utility reproduces a known dividend ex-date drop within tolerance.
4. At least three distinct hypotheses have been run through the full gauntlet, with written verdicts.

### Out of scope for v1.1

LLM text reading (v3.1). Text handling here is keyword and rule based only.

---

## v2.0 — Paper Loop

**Goal.** Run the strategy forward in real time without money. This is where backtest assumptions
meet actual daily data, and where most surprises appear.

### Requirements

| ID | Requirement | Task | Priority |
|---|---|---|---|
| V20-01 | Daily signal runner: refresh data, build universe, compute features, emit target portfolio for the next session | [I1](tasks/I-paper-loop.md) | P0 |
| V20-02 | Paper portfolio state: persistent positions, cash, and cost basis, separate from any backtest | [I2](tasks/I-paper-loop.md) | P0 |
| V20-03 | Order sheet: human-readable buy/sell list with symbol, lots, limit price suggestion, tick-valid price, estimated cost, and the binding risk rules | [I3](tasks/I-paper-loop.md) | P0 |
| V20-04 | Fill entry: the operator records actual fills (price, qty, fees) and the paper portfolio reconciles | [I4](tasks/I-paper-loop.md) | P0 |
| V20-05 | Slippage measurement: actual fill vs the price the model assumed, tracked per trade and aggregated | [I4](tasks/I-paper-loop.md) | P0 |
| V20-06 | Pre-trade check: refuses to emit an order that violates any risk rule or market rule | [I3](tasks/I-paper-loop.md) | P0 |
| V20-07 | Daily run is idempotent and safe to re-run; a second run on the same date does not duplicate orders | [I1](tasks/I-paper-loop.md) | P0 |
| V20-08 | Scheduled execution (Windows Task Scheduler or cron) with a failure notification path | [I5](tasks/I-paper-loop.md) | P2 |

### Acceptance criteria

1. Twenty consecutive trading days of signal → order sheet → recorded fills, with no manual
   patching of state.
2. Paper portfolio NAV reconciles to `sum(positions × close) + cash` to within 0.01 THB daily.
3. Measured slippage is reported against the backtest's modelled slippage; if realised slippage
   is worse, the backtest assumption is updated and affected strategies are re-gated.
4. Re-running `mqf signals daily` twice on the same date is a no-op the second time.

### Out of scope for v2.0

Any automated order placement. Every order in v2.0 is typed into the broker by a human.

---

## v2.1 — Monitoring

**Goal.** Detect decay and divergence early, because a strategy that stopped working looks
exactly like a strategy having a bad month until you measure it.

### Requirements

| ID | Requirement | Task | Priority |
|---|---|---|---|
| V21-01 | Live-vs-backtest tracker: realised return, Sharpe, hit rate, and turnover against the backtest's confidence band | [J1](tasks/J-monitoring.md) | P0 |
| V21-02 | Decay alert: fires when realised performance drifts outside the backtest band for N consecutive periods | [J1](tasks/J-monitoring.md) | P0 |
| V21-03 | Risk monitor: position, sector, and liquidity cap breaches flagged daily | [J2](tasks/J-monitoring.md) | P0 |
| V21-04 | Drawdown kill-switch: at the configured threshold, blocks new entries and emits a flatten list | [J2](tasks/J-monitoring.md) | P0 |
| V21-05 | Anomaly flags on held names: unusual volume, gap moves, trading halts, new announcements | [J3](tasks/J-monitoring.md) | P1 |
| V21-06 | Daily digest: one-page Markdown/HTML summary of portfolio, signals, alerts, and pending actions | [J4](tasks/J-monitoring.md) | P1 |
| V21-07 | Alert delivery (email or file drop), with alert state persisted so the same alert does not repeat daily | [J3](tasks/J-monitoring.md) | P2 |

### Acceptance criteria

1. Injecting a synthetic −15% drift into paper returns triggers the decay alert within the
   configured window, and not before.
2. The kill-switch blocks new entries in a simulated drawdown scenario and the block is visible
   on the order sheet.
3. The daily digest is produced unattended for 10 consecutive days.

---

## v3.0 — Assisted Live Execution

**Goal.** Place real orders through a broker API, with a human approving every one. This is the
first version that can lose money through a bug, so its requirements are mostly about refusing
to act.

> **Precondition.** Do not start v3.0 until v2.0 has run for at least one full quarter and
> measured slippage is consistent with the backtest assumptions. Automating an unvalidated loop
> only makes mistakes faster.

### Requirements

| ID | Requirement | Task | Priority |
|---|---|---|---|
| V30-01 | Broker adapter interface (`place`, `cancel`, `status`, `positions`, `balances`) with one concrete implementation | [K1](tasks/K-live-execution.md) | P0 |
| V30-02 | Credential handling: OS keyring or env only, never in config or logs; redaction test | [K1](tasks/K-live-execution.md) | P0 |
| V30-03 | Approval gate: no order reaches the broker without an explicit per-order human confirmation | [K2](tasks/K-live-execution.md) | P0 |
| V30-04 | Dry-run mode as the default; live mode requires an explicit flag plus a config toggle plus a typed confirmation | [K2](tasks/K-live-execution.md) | P0 |
| V30-05 | Idempotency: every order carries a client order ID; replays and retries cannot double-submit | [K3](tasks/K-live-execution.md) | P0 |
| V30-06 | Order lifecycle tracking: submitted → partial → filled → cancelled → rejected, all persisted | [K3](tasks/K-live-execution.md) | P0 |
| V30-07 | Daily reconciliation: broker positions, cash, and fees vs the internal ledger; a mismatch halts trading | [K4](tasks/K-live-execution.md) | P0 |
| V30-08 | Hard kill-switch: a single command cancels all working orders and blocks new submissions | [K5](tasks/K-live-execution.md) | P0 |
| V30-09 | Rate limiting and broker error handling with an exponential backoff and a circuit breaker | [K1](tasks/K-live-execution.md) | P1 |
| V30-10 | Audit log: every request and response, timestamped and append-only, credentials redacted | [K3](tasks/K-live-execution.md) | P0 |

### Acceptance criteria

1. Ten real orders placed, each individually approved, each reconciled to the ledger the same day.
2. Killing the process mid-submit and restarting does not duplicate an order.
3. A deliberately corrupted reconciliation halts trading and requires a manual reset.
4. No credential appears in any log file — verified by an automated scan of `runs/` and logs.
5. Live mode cannot be entered by accident: a fresh checkout with default config cannot place an
   order without three separate deliberate actions.

### Out of scope for v3.0

Fully unattended trading. A human approves every order in v3.x. Removing the approval gate is
not a planned feature.

---

## v3.1 — LLM Research Layer

**Goal.** Read Thai filings and news at a volume a human cannot. Deliberately last, because it is
the component most likely to produce confident nonsense, and it is only trustworthy once there is
a statistical harness to check it against.

### Requirements

| ID | Requirement | Task | Priority |
|---|---|---|---|
| V31-01 | Thai filing reader: structured extraction from SET announcements (event type, entities, amounts, dates) | [L1](tasks/L-llm-layer.md) | P0 |
| V31-02 | Extraction outputs are stored with `knowledge_date` equal to the announcement timestamp and a model/prompt version tag | [L1](tasks/L-llm-layer.md) | P0 |
| V31-03 | LLM-assisted governance red flags, benchmarked **against the v1.1 rule-based baseline** on a labelled set | [L2](tasks/L-llm-layer.md) | P0 |
| V31-04 | Labelled evaluation set of historical filings (including known fraud cases) with precision/recall reporting | [L2](tasks/L-llm-layer.md) | P0 |
| V31-05 | News/sentiment feature with the same point-in-time discipline as any other feature | [L3](tasks/L-llm-layer.md) | P1 |
| V31-06 | Cost and rate controls: token budget per run, caching by content hash, batch processing | [L4](tasks/L-llm-layer.md) | P1 |
| V31-07 | Determinism and versioning: prompt version, model ID, and temperature recorded per extraction; re-extraction is explicit, never silent | [L4](tasks/L-llm-layer.md) | P0 |
| V31-08 | **Hard boundary:** no LLM output may size a position, approve an order, or set a risk limit | [L4](tasks/L-llm-layer.md) | P0 |

### Acceptance criteria

1. The LLM screen's precision and recall on the labelled set are reported next to the rule-based
   baseline. If it does not beat the baseline, it is not promoted — and that outcome is recorded,
   not retried until it wins.
2. Any feature derived from LLM output passes the same leakage test as a price feature.
3. A code-level check (test + import contract) proves no LLM output reaches `risk/` or execution.
4. Re-running extraction on unchanged text is a cache hit and costs nothing.

---

## v4.0 — Scale

**Goal.** More than one strategy, more capital, and a policy for splitting it. Only relevant once
at least two strategies have survived the gate and run live.

### Requirements

| ID | Requirement | Priority |
|---|---|---|
| V40-01 | Multi-strategy portfolio: combine target portfolios with per-strategy capital allocation | P0 |
| V40-02 | Netting: two strategies wanting opposite actions on one name resolve to a single order | P0 |
| V40-03 | Allocation policy: rule-based (equal, risk-parity, or performance-weighted with a floor and cap) | P1 |
| V40-04 | Strategy retirement policy: criteria and process for switching a strategy off | P0 |
| V40-05 | Capital scaling review: re-check liquidity caps and capacity estimates at the new account size | P0 |
| V40-06 | Tax and record keeping export: realised gains, dividends, and withholding tax by year | P1 |
| V40-07 | Correlation monitoring between running strategies | P1 |

### Acceptance criteria

1. Two strategies run simultaneously with a documented allocation, and orders net correctly.
2. Capacity analysis is rerun at the new capital level and any strategy that fails the liquidity
   cap is downsized or retired automatically.
3. A full year of records exports cleanly for tax purposes.

---

## Cross-version rules

These hold in every version and are not re-litigated per release.

1. **No look-ahead, ever.** Any new data source enters through the bitemporal store with a
   justified `knowledge_date`.
2. **Risk rules are never advisory.** No version adds an override path for a human or a model.
3. **Backtest and live share one `market/` module.** A cost or rule change applies to both, or it
   is not merged.
4. **No promotion without a gate verdict.** Applies to paper promotion (v2.0) and live promotion
   (v3.0) alike.
5. **Every version ships its tests.** A version is not done when the feature works; it is done
   when a regression would fail CI.
6. **Constants are config, sourced and dated.** Fees, lot sizes, bands, and tax rates carry a
   comment with the source and the date verified.
