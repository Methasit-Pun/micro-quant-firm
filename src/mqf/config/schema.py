"""Typed configuration models.

Every monetary or rate field is `Decimal`, never `float` (A2 requirement 3):
float arithmetic on money is how reconciliation failures happen. Values are
loaded from YAML as strings and parsed into `Decimal` — see
[loader.py](loader.py) for why the YAML loader itself matters here.

`CostConfig` and `MarketConfig` are sourced from external SET/broker
publications that change over time, so `source_note` and `verified_on` are
required fields, not documentation (PRD assumption 5).
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class _StrictModel(BaseModel):
    """Base model: unknown keys are a hard error, never silently ignored."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class PathsConfig(_StrictModel):
    """Filesystem layout. All paths relative to the repo root unless absolute."""

    store: Path
    lake: Path
    runs: Path


class TickBand(_StrictModel):
    """One row of the SET tick-size table: price strictly below `below_thb` uses `tick_thb`."""

    below_thb: Decimal
    tick_thb: Decimal


class CommissionTier(_StrictModel):
    """One row of a tiered commission table, applied to notional below `max_notional_thb`."""

    max_notional_thb: Decimal | None  # None = catch-all (last tier)
    rate: Decimal


class CostConfig(_StrictModel):
    """SET retail cash-account cost model. Owned by E1; A2 ships placeholders only."""

    commission_rate: Decimal
    commission_min_thb: Decimal
    min_commission_basis: Literal["per_trade", "per_day"]
    trading_fee_rate: Decimal
    clearing_fee_rate: Decimal
    regulatory_fee_rate: Decimal
    vat_rate: Decimal
    vat_applies_to: tuple[str, ...]
    source_note: str
    verified_on: date
    commission_tiers: tuple[CommissionTier, ...] = ()

    @field_validator("source_note")
    @classmethod
    def _source_note_non_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("source_note must not be empty — record where these rates came from")
        return v


class MarketConfig(_StrictModel):
    """Board lot, tick table, price bands. Owned by E2; A2 ships placeholders only."""

    board_lot_size: int
    tick_table: tuple[TickBand, ...]
    price_band_pct: Decimal
    dynamic_band_pct: Decimal
    source_note: str
    verified_on: date
    dynamic_band_effective_date: date = date(2023, 1, 1)
    dynamic_band_cooling_days: int = 1
    symbol_lot_overrides: dict[str, int] = Field(default_factory=dict)

    @field_validator("source_note")
    @classmethod
    def _source_note_non_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("source_note must not be empty — record where these rates came from")
        return v

    @field_validator("board_lot_size")
    @classmethod
    def _board_lot_positive(cls, v: int) -> int:
        if v <= 0:
            raise ValueError("board_lot_size must be positive")
        return v


class SizingConfig(_StrictModel):
    """Portfolio construction sizing parameters. Owned by F2."""

    cash_buffer_pct: Decimal = Decimal("0.02")
    rebalance_tolerance: Decimal = Decimal("0.20")
    settlement_days: int = 2
    settlement_available_immediately: bool = False


class RiskConfig(_StrictModel):
    """Hard-coded risk and sizing limits. Owned by F1; A2 ships PRD-default placeholders."""

    max_position_weight: Decimal
    max_positions: int
    liquidity_cap_pct_adv: Decimal
    max_sector_weight: Decimal
    stop_loss_pct: Decimal | None
    drawdown_kill_switch_pct: Decimal
    max_gross_exposure: Decimal
    sizing: SizingConfig = SizingConfig()
    # Owned by G4 (GATE_MAX_DD): the gate's acceptability bar for OOS max
    # drawdown. Distinct from `drawdown_kill_switch_pct`, which is a live
    # trading rule enforced inside the backtest loop itself.
    max_acceptable_dd: Decimal = Decimal("-0.25")


class ExecutionConfig(_StrictModel):
    """Execution simulator parameters. Owned by E4."""

    slippage_model: Literal["spread_plus_impact", "zero"] = "spread_plus_impact"
    impact_k: Decimal = Decimal("0.1")
    max_participation_pct: Decimal = Decimal("0.10")
    unfilled_policy: Literal["carry", "cancel"] = "carry"
    carry_days: int = 2


class BacktestRunConfig(_StrictModel):
    """Backtest engine parameters. Owned by E3."""

    initial_capital: Decimal = Decimal("50000")
    execution_timing: Literal["next_open", "next_close"] = "next_open"
    delisting_haircut_pct: Decimal = Decimal("0.00")
    seed: int = 42
    signal_lag_days: int = 1

    @field_validator("signal_lag_days")
    @classmethod
    def _lag_must_be_positive(cls, v: int) -> int:
        if v < 1:
            raise ValueError(
                "signal_lag_days must be >= 1; executing on the signal date is look-ahead bias"
            )
        return v


class TaxConfig(_StrictModel):
    """Tax parameters for the ledger. Owned by E5."""

    dividend_withholding_rate: Decimal = Decimal("0.10")


class LedgerConfig(_StrictModel):
    """Ledger bookkeeping parameters. Owned by E5."""

    cost_basis_method: Literal["average_cost"] = "average_cost"
    settlement_days: int = 2


class FeaturesConfig(_StrictModel):
    """Feature computation settings. Consumed by D1."""

    cache_enabled: bool = False
    cache_dir: Path = Path("data/cache")


class MetricsConfig(_StrictModel):
    """Metrics library constants. Consumed by H1."""

    risk_free_rate: Decimal = Decimal("0.0175")
    trading_days_per_year: int = 245
    turnover_definition: str = "one_way_over_avg_nav"


class WalkForwardConfig(_StrictModel):
    """Rolling walk-forward window lengths. Consumed by G1."""

    train_months: int = 12
    test_months: int = 3
    step_months: int = 3


class ValidationConfig(_StrictModel):
    """Validation gauntlet parameters (G1-G3). Thresholds are part of config_hash (G3 req 5)."""

    embargo_days: int = 21
    holdout_months: int = 12
    walk_forward: WalkForwardConfig = WalkForwardConfig()
    pbo_splits: int = 16
    dsr_benchmark_sharpe: Decimal = Decimal("0.0")
    knife_edge_threshold: Decimal = Decimal("0.5")
    cost_multiples: tuple[Decimal, ...] = (
        Decimal("1.0"), Decimal("1.5"), Decimal("2.0"), Decimal("3.0"),
    )
    regime_boundaries: tuple[date, ...] = (date(2020, 3, 1), date(2023, 6, 1))
    baseline_iterations: int = 100
    baseline_percentile: Decimal = Decimal("95")


class GateConfig(_StrictModel):
    """Promotion gate thresholds (G4). No override/bypass field belongs here -- see G4 req 6."""

    verdict_ttl_days: int = 180
    min_oos_sharpe: Decimal = Decimal("0.5")
    dsr_confidence: Decimal = Decimal("0.95")
    max_pbo: Decimal = Decimal("0.5")
    max_cost_share: Decimal = Decimal("0.5")
    min_capacity_thb: Decimal = Decimal("50000")


class SourceEntryConfig(_StrictModel):
    """One external data source adapter's endpoint, terms, and rate limit."""

    base_url: str | None = None
    rate_limit_per_minute: int | None = None
    terms_of_use: str
    enabled: bool = False


class SourcesConfig(_StrictModel):
    """All configured external data source adapters, keyed by source id."""

    sources: dict[str, SourceEntryConfig] = Field(default_factory=dict)


class IngestConfig(_StrictModel):
    """Data ingestion settings shared across B1–B5 source adapters."""

    history_start: date = date(2015, 1, 1)
    prices_primary: str = "yfinance"
    prices_crosscheck: str | None = None
    security_master_primary: str = "yfinance"
    corporate_actions_primary: str = "yfinance"
    flows_primary: str = "csv_import"
    calendar_forward_months: int = 12
    batch_size: int = 50


class StoreConfig(_StrictModel):
    """Point-in-time store read defaults. Consumed by C2."""

    dividend_adjusted: bool = True
    adjust_volume: bool = True


class QualityConfig(_StrictModel):
    """Data quality check thresholds. Consumed by C3."""

    stale_symbol_days: int = 10
    crosscheck_tolerance_bps: Decimal = Decimal("50")


class UniversePresetConfig(_StrictModel):
    """One named universe filter preset. Referenced by a `StrategySpec` by name. Consumed by C4."""

    min_adv_thb: Decimal
    adv_window: int = 20
    min_price_thb: Decimal
    max_price_thb: Decimal | None = None
    boards: tuple[str, ...] = ("SET",)
    index_member: str | None = None
    min_listing_days: int = 250
    exclude_halted: bool = True
    max_symbols: int | None = None


class ReportingConfig(_StrictModel):
    """Tearsheet rendering settings. Consumed by H2."""

    output_dir: Path = Path("reports")
    benchmark_symbol: str = "SET"
    chart_theme: str = "default"


class AppConfig(_StrictModel):
    """The merged, validated configuration for one run. Every run records its `config_hash`."""

    paths: PathsConfig
    costs: CostConfig
    market: MarketConfig
    risk: RiskConfig
    sources: SourcesConfig
    store: StoreConfig = StoreConfig()
    quality: QualityConfig = QualityConfig()
    universes: dict[str, UniversePresetConfig] = Field(default_factory=dict)
    execution: ExecutionConfig = ExecutionConfig()
    backtest: BacktestRunConfig = BacktestRunConfig()
    tax: TaxConfig = TaxConfig()
    ledger: LedgerConfig = LedgerConfig()
    ingest: IngestConfig = IngestConfig()
    features: FeaturesConfig = FeaturesConfig()
    metrics: MetricsConfig = MetricsConfig()
    validation: ValidationConfig = ValidationConfig()
    gate: GateConfig = GateConfig()
    reporting: ReportingConfig = ReportingConfig()

    def config_hash(self) -> str:
        """SHA-256 of the canonical JSON dump. Stable under key order; sensitive to any value."""
        canonical = _canonicalize(self.model_dump(mode="python"))
        blob = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _canonicalize(value: Any) -> Any:
    """Recursively convert to JSON-safe, order-stable primitives.

    Decimal and date/datetime round-trip through `str` rather than float, so the
    hash never depends on binary float representation.
    """
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {
            str(k): _canonicalize(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))
        }
    if isinstance(value, (list, tuple)):
        return [_canonicalize(v) for v in value]
    return value


class QualityWaiver(_StrictModel):
    """One deliberate, time-boxed exception to a data quality check (C3)."""

    check_id: str
    scope: str
    reason: str
    expires_on: date

    @field_validator("reason")
    @classmethod
    def _reason_non_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("a quality waiver must state a reason")
        return v
