# Architecture — Micro Quant Firm

Companion to [PRD.md](PRD.md). This document fixes module boundaries and the interfaces
between them so components can be built independently and in parallel.

## 1. Principles

1. **The store is the only source of truth.** Nothing reads a CSV off disk mid-backtest.
2. **`as_of()` is the only read path for research.** Anything else is a look-ahead bug waiting
   to happen. Enforced by test, not by discipline.
3. **Risk rules are code, not judgment.** They sit between portfolio construction and the
   execution simulator and cannot be bypassed by a strategy.
4. **Market reality is a module, not a constant.** Costs, board lots, tick sizes, and price bands
   live in `market/` and are shared verbatim by backtest, and later by paper and live execution.
   One implementation, so backtest and live can never disagree.
5. **Runs are immutable artifacts.** A result you cannot reproduce did not happen.
6. **Layer dependencies point one way**: `data → features → backtest → validation → reporting`.
   No upward imports. Enforced with an import-linter contract in CI.

## 2. Repository layout

```
micro-quant-firm/
├── docs/                       # PRD, architecture, data model, versions, tasks
├── config/
│   ├── base.yaml               # paths, date ranges, defaults
│   ├── costs.yaml              # commission tiers, fees, VAT, min commission
│   ├── market.yaml             # board lot, tick table, price bands, holidays
│   ├── risk.yaml               # position caps, liquidity caps, stops
│   └── sources.yaml            # data source endpoints, rate limits, terms-of-use notes
├── src/mqf/
│   ├── cli.py                  # `mqf` entry point (typer)
│   ├── config/                 # typed config loading + validation (pydantic)
│   ├── data/
│   │   ├── sources/            # one adapter per external source (A-tier: fetch only)
│   │   ├── ingest/             # raw → parquet lake → store loaders
│   │   ├── store/              # DuckDB schema, migrations, as_of() query layer
│   │   └── quality/            # validators, reconciliation, snapshot hashing
│   ├── universe/               # per-date tradable universe construction
│   ├── features/               # feature framework + library
│   ├── market/                 # costs, board lots, ticks, price bands, calendar
│   ├── backtest/               # engine, portfolio, execution simulator, ledger
│   ├── risk/                   # hard-coded rule set + rule engine
│   ├── strategy/               # StrategySpec, registry, promotion status
│   ├── validation/             # splits, walk-forward, PBO/DSR, robustness suite, gate
│   └── reporting/              # metrics, tearsheet, run artifacts
├── tests/
│   ├── unit/
│   ├── golden/                 # hand-computed expected values (costs, lots, ledger)
│   └── integration/
├── data/                       # gitignored
│   ├── raw/                    # immutable parquet snapshots, partitioned by fetch date
│   └── mqf.duckdb              # the store
├── runs/                       # gitignored; immutable run artifacts
├── notebooks/                  # exploration only; never imported by src
└── pyproject.toml
```

## 3. Layer responsibilities

| Layer | Package | Owns | Must not |
|---|---|---|---|
| Sources | `data/sources` | HTTP/file fetch, rate limiting, retries, raw payload | Parse business meaning, write to the store |
| Ingest | `data/ingest` | Raw → typed frames → store loads, idempotency, `knowledge_date` stamping | Reach the network directly |
| Store | `data/store` | Schema, migrations, `as_of()` reads, snapshot hashes | Contain strategy logic |
| Quality | `data/quality` | Validation rules, gap/outlier detection, reconciliation reports | Silently repair data |
| Universe | `universe` | Per-date tradable set plus rejection reasons | Look at future data |
| Features | `features` | Deterministic feature computation from `as_of()` frames | Fetch data, place orders |
| Market | `market` | Costs, lots, ticks, bands, trading calendar | Know about strategies |
| Risk | `risk` | Rule evaluation, order resize/reject with rule IDs | Be optional or overridable |
| Backtest | `backtest` | Event loop, portfolio state, fills, ledger | Compute features or fetch data |
| Strategy | `strategy` | `StrategySpec` definition, registry, promotion state | Contain engine logic |
| Validation | `validation` | Splits, statistics, gauntlet verdict | Be skippable by a strategy |
| Reporting | `reporting` | Metrics, tearsheets, artifact writing | Mutate any input |

## 4. Core interfaces

These signatures are the contract between tasks. Changing one requires updating this file
and the affected task specs.

### 4.1 Store

```python
# mqf/data/store/reader.py
class AsOfReader(Protocol):
    def prices(
        self, symbols: Sequence[str] | None, start: date, end: date,
        as_of: date, adjusted: bool = True,
    ) -> pl.DataFrame: ...

    def fundamentals(
        self, symbols: Sequence[str], metrics: Sequence[str], as_of: date,
    ) -> pl.DataFrame: ...

    def investor_flows(self, start: date, end: date, as_of: date) -> pl.DataFrame: ...

    def announcements(self, symbols, start: date, end: date, as_of: date) -> pl.DataFrame: ...

    def security_master(self, as_of: date) -> pl.DataFrame: ...

    def snapshot_hash(self) -> str:
        """Content hash of the store state; embedded in every run artifact."""
```

Every method filters `knowledge_date <= as_of`. There is no non-`as_of` read path
exposed to `features/`, `backtest/`, or `strategy/`.

### 4.2 Universe

```python
# mqf/universe/builder.py
@dataclass(frozen=True)
class UniverseConfig:
    min_adv_thb: float = 5_000_000
    min_price_thb: float = 1.0
    boards: tuple[str, ...] = ("SET",)
    index_member: str | None = None      # e.g. "SET100"
    min_listing_days: int = 250

def build_universe(reader: AsOfReader, cfg: UniverseConfig, trade_date: date) -> UniverseResult:
    """Returns included symbols and a per-symbol rejection reason for the rest."""
```

### 4.3 Features

```python
# mqf/features/base.py
class Feature(Protocol):
    name: str
    lookback_days: int
    dependencies: tuple[str, ...]

    def compute(self, panel: Panel, as_of: date) -> pl.DataFrame:
        """Returns one row per (symbol, date) with column `name`. Never reads beyond `as_of`."""
```

### 4.4 Strategy

```python
# mqf/strategy/spec.py
@dataclass(frozen=True)
class StrategySpec:
    id: str
    hypothesis: str               # the economic rationale, in prose; required, non-empty
    universe: UniverseConfig
    features: tuple[FeatureRef, ...]
    signal: SignalDef             # how features map to a per-symbol score
    entry: RuleDef
    exit: RuleDef
    rebalance: RebalanceDef       # e.g. weekly, monthly, on-signal
    sizing: SizingDef             # equal weight, score weight, vol target
    params: Mapping[str, Any]
    param_grid: Mapping[str, Sequence[Any]]   # for robustness testing
```

### 4.5 Risk

```python
# mqf/risk/engine.py
@dataclass(frozen=True)
class RiskDecision:
    approved_qty: int             # in shares, board-lot aligned
    binding_rules: tuple[str, ...]  # rule IDs that resized or rejected

class RiskEngine:
    def apply(self, order: ProposedOrder, state: PortfolioState, ctx: MarketContext) -> RiskDecision: ...
```

### 4.6 Market rules and costs

```python
# mqf/market/costs.py
def round_trip_cost(notional: float, cfg: CostConfig) -> CostBreakdown: ...
def cost_of_side(notional: float, side: Side, cfg: CostConfig) -> CostBreakdown: ...

# mqf/market/rules.py
def board_lot(symbol: str, price: float) -> int: ...
def tick_size(price: float) -> float: ...
def price_band(prev_close: float) -> tuple[float, float]: ...   # ceiling / floor
def is_halted(symbol: str, trade_date: date, ctx: MarketContext) -> bool: ...
```

### 4.7 Backtest

```python
# mqf/backtest/engine.py
def run_backtest(spec: StrategySpec, window: DateWindow, cfg: BacktestConfig) -> RunArtifact: ...

@dataclass(frozen=True)
class RunArtifact:
    run_id: str
    config_hash: str
    data_snapshot_hash: str
    equity_curve: pl.DataFrame     # date, cash, positions_value, nav
    blotter: pl.DataFrame          # every order: proposed, approved, filled, costs, rules
    positions: pl.DataFrame        # daily holdings
    metrics: Mapping[str, float]
```

### 4.8 Validation

```python
# mqf/validation/gate.py
@dataclass(frozen=True)
class GateVerdict:
    strategy_id: str
    verdict: Literal["PASS", "FAIL"]
    checks: tuple[CheckResult, ...]   # each with id, passed, value, threshold, note
    trials_used: int
    report_path: Path

def run_gauntlet(spec: StrategySpec, cfg: GauntletConfig) -> GateVerdict: ...
```

## 5. Data flow (backtest run)

```
StrategySpec
     │
     ├─► UniverseBuilder ──(per date)──► symbols
     │         │ AsOfReader
     ├─► FeatureEngine ───────────────► feature panel
     │
     ├─► SignalEngine ────────────────► per-symbol scores
     │
     ├─► PortfolioConstructor ────────► target weights
     │         │  (board-lot aware, cash-aware)
     ├─► RiskEngine ──────────────────► approved orders  ◄─ risk.yaml
     │
     ├─► ExecutionSimulator ──────────► fills  ◄─ market/ (costs, ticks, bands, halts)
     │
     └─► Ledger ──────────────────────► RunArtifact ──► reporting/
```

## 6. Key decisions and rationale

| # | Decision | Why | Alternative rejected |
|---|---|---|---|
| D1 | DuckDB + Parquet, no server | Single operator, laptop-local, columnar speed, zero ops | Postgres/Timescale: ops burden with no multi-user need |
| D2 | Bitemporal columns on every fact table | Look-ahead prevention must be structural | Separate "as-of snapshots" per date: storage blowup |
| D3 | Store raw prices plus corporate actions, adjust at query time | Vendor-adjusted series silently restate history | Store adjusted prices: unfixable look-ahead |
| D4 | Polars as the frame library | Speed and strict schemas; pandas at the edges only | pandas everywhere: slower, looser typing |
| D5 | Own backtest engine, not vectorbt/backtrader | Board lots, SET fee stack, price bands, and PIT reads are the whole point and are not first-class in existing libraries | Off-the-shelf: fighting the framework on every constraint |
| D6 | Shared `market/` module between backtest and (future) live | Backtest-live divergence is the classic killer | Duplicated logic per path |
| D7 | Promotion gate in code with a trial counter | The operator is the person most likely to fool themselves | Checklist in a doc: not enforced |
| D8 | CLI-first, no web UI in v1 | Fast to build, scriptable, testable | Dashboard first: UI cost before there is anything to look at |

## 7. Command surface (v1)

```
mqf data refresh [--source all|prices|flows|fundamentals|announcements] [--since DATE]
mqf data verify  [--report]
mqf data snapshot-hash

mqf universe show --date 2026-09-16

mqf features compute --feature mom_12_1 --date 2026-09-16
mqf features leakage-test

mqf backtest run --spec specs/mean_reversion_v1.yaml --start 2015-01-01 --end 2023-12-31
mqf backtest compare --runs RUN_A RUN_B

mqf validate gauntlet --spec specs/mean_reversion_v1.yaml
mqf strategy list | promote | status

mqf report tearsheet --run RUN_ID
```

v2 adds `mqf signals daily`, `mqf paper ...`, `mqf monitor ...`.
v3 adds `mqf live ...` behind an explicit confirmation flag.
See [VERSIONS.md](VERSIONS.md).
