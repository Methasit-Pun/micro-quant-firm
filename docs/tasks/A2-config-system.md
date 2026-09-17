# A2 — Typed config system and config hashing

| | |
|---|---|
| **Version** | v0.1 |
| **Epic** | A — Foundation |
| **Size** | M (1–2 days) |
| **Depends on** | A1 |
| **Blocks** | A3, B*, C1, E1, E2, F1 |

## Objective

Load, validate, and hash all configuration so that every run records exactly the parameters that
produced it, and an invalid config fails at startup rather than mid-backtest.

## Why it matters

Every number that matters in this system — commission rate, board lot, position cap, cost
assumptions — is config. Reproducibility (PRD G5) requires that a run can name its config
exactly, and the validation gate requires that nobody can quietly change a threshold between runs.

## Scope

**In:** pydantic models for every config file, YAML loading with env overrides, validation,
`config_hash`, a `--config` CLI override path.
**Out:** the values themselves (they are owned by the tasks that use them: E1 costs, E2 market,
F1 risk).

## Interface

```python
# mqf/config/schema.py
class CostConfig(BaseModel):          # owned by E1
    commission_rate: Decimal          # per side, e.g. 0.00157
    commission_min_thb: Decimal       # per-day or per-trade, see min_commission_basis
    min_commission_basis: Literal["per_trade", "per_day"]
    trading_fee_rate: Decimal         # SET
    clearing_fee_rate: Decimal        # TSD
    regulatory_fee_rate: Decimal
    vat_rate: Decimal                 # applied to commission and fees per config
    vat_applies_to: tuple[str, ...]
    source_note: str                  # where these came from
    verified_on: date                 # when the operator last checked them

class MarketConfig(BaseModel): ...    # owned by E2
class RiskConfig(BaseModel): ...      # owned by F1
class PathsConfig(BaseModel): ...
class SourcesConfig(BaseModel): ...

class AppConfig(BaseModel):
    paths: PathsConfig
    costs: CostConfig
    market: MarketConfig
    risk: RiskConfig
    sources: SourcesConfig

    def config_hash(self) -> str:
        """SHA-256 of the canonical JSON dump. Embedded in every run artifact."""

def load_config(path: Path | None = None, overrides: Mapping[str, Any] | None = None) -> AppConfig: ...
```

## Detailed requirements

1. YAML files in `config/`, one per domain, merged into `AppConfig`.
2. Environment variable overrides with an `MQF_` prefix, using `__` for nesting
   (`MQF_RISK__MAX_POSITION_WEIGHT=0.10`). Documented in the README.
3. **All monetary and rate fields are `Decimal`, never `float`.** Money arithmetic in floats
   produces reconciliation failures that are tedious to find later.
4. Validation is strict: unknown keys are an error, not ignored. A typo in a risk limit must not
   silently fall back to a default.
5. `source_note` and `verified_on` are **required** on `CostConfig` and `MarketConfig`. These
   values come from external publications that change; an unsourced, undated fee constant is a
   liability (PRD assumption 5).
6. `config_hash` is stable: key ordering, whitespace, and comments must not change it; a changed
   value must change it. Cover both directions with a test.
7. A `config/quality_waivers.yaml` schema for data quality exceptions, each requiring a reason and
   an expiry date (consumed by [C3](C3-data-quality-checks.md)).
8. `load_config` emits a startup log line with the hash and any active env overrides.

## Acceptance criteria

- [ ] An unknown key in any YAML file raises a clear error naming the file and key
- [ ] A missing `verified_on` on costs or market config fails validation
- [ ] Reordering keys in a YAML file does not change `config_hash`
- [ ] Changing one rate by 0.00001 does change `config_hash`
- [ ] Env override sets a nested value and appears in the startup log
- [ ] Every rate field round-trips as `Decimal` with no float conversion anywhere in the path

## Tests

`tests/unit/config/`: hash stability, hash sensitivity, strict validation, env override
precedence, Decimal preservation, waiver expiry parsing.

## Traps

- pydantic will happily coerce `0.00157` (a float literal in YAML) into a `Decimal` that carries
  float imprecision. Load YAML scalars as strings and construct `Decimal` from the string.
- Do not put secrets in config. There are none in v1 (NFR6); the broker credential path arrives
  in [K1](K-live-execution.md) and uses the OS keyring.

## Config touched

Creates `config/base.yaml`, `config/costs.yaml`, `config/market.yaml`, `config/risk.yaml`,
`config/sources.yaml`, `config/quality_waivers.yaml` — with placeholder values and TODO markers
for the tasks that own them.
