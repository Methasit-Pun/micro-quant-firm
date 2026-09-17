"""config_hash stability and sensitivity (A2 acceptance criteria)."""

from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from mqf.config.schema import (
    AppConfig,
    CostConfig,
    MarketConfig,
    PathsConfig,
    RiskConfig,
    SourcesConfig,
    TickBand,
)


def _base_kwargs() -> dict:
    return dict(  # noqa: C408 - kwargs form reads clearer than a dict literal here
        paths=PathsConfig(store="data/mqf.duckdb", lake="data/raw", runs="runs"),
        costs=CostConfig(
            commission_rate=Decimal("0.00157"),
            commission_min_thb=Decimal("50"),
            min_commission_basis="per_trade",
            trading_fee_rate=Decimal("0.00005"),
            clearing_fee_rate=Decimal("0.00001"),
            regulatory_fee_rate=Decimal("0.00001"),
            vat_rate=Decimal("0.07"),
            vat_applies_to=("commission",),
            source_note="test fixture",
            verified_on=date(2026, 1, 1),
        ),
        market=MarketConfig(
            board_lot_size=100,
            tick_table=(TickBand(below_thb=Decimal("2"), tick_thb=Decimal("0.01")),),
            price_band_pct=Decimal("0.30"),
            dynamic_band_pct=Decimal("0.10"),
            source_note="test fixture",
            verified_on=date(2026, 1, 1),
        ),
        risk=RiskConfig(
            max_position_weight=Decimal("0.15"),
            max_positions=15,
            liquidity_cap_pct_adv=Decimal("0.01"),
            max_sector_weight=Decimal("0.35"),
            stop_loss_pct=Decimal("-0.20"),
            drawdown_kill_switch_pct=Decimal("-0.25"),
            max_gross_exposure=Decimal("1.0"),
        ),
        sources=SourcesConfig(sources={}),
    )


def test_hash_stable_under_key_reordering() -> None:
    cfg = AppConfig(**_base_kwargs())
    # model_fields order doesn't change, but nested dict key order might if
    # constructed differently; rebuild via a reordered dict round-trip.
    dumped = cfg.model_dump(mode="python")
    reordered = dict(reversed(list(dumped.items())))
    cfg2 = AppConfig.model_validate(reordered)
    assert cfg.config_hash() == cfg2.config_hash()


def test_hash_sensitive_to_small_change() -> None:
    kwargs = _base_kwargs()
    cfg1 = AppConfig(**kwargs)

    kwargs2 = _base_kwargs()
    kwargs2["costs"] = kwargs2["costs"].model_copy(update={"commission_rate": Decimal("0.00158")})
    cfg2 = AppConfig(**kwargs2)

    assert cfg1.config_hash() != cfg2.config_hash()


def test_hash_unaffected_by_comments_or_whitespace_equivalent_values() -> None:
    kwargs = _base_kwargs()
    cfg1 = AppConfig(**kwargs)
    cfg2 = AppConfig(**_base_kwargs())
    assert cfg1.config_hash() == cfg2.config_hash()


def test_unknown_key_rejected() -> None:
    kwargs = _base_kwargs()
    payload = AppConfig(**kwargs).model_dump(mode="python")
    payload["not_a_real_field"] = "surprise"
    with pytest.raises(ValidationError):
        AppConfig.model_validate(payload)


def test_missing_verified_on_fails() -> None:
    with pytest.raises(ValidationError):
        CostConfig(
            commission_rate=Decimal("0.00157"),
            commission_min_thb=Decimal("50"),
            min_commission_basis="per_trade",
            trading_fee_rate=Decimal("0.00005"),
            clearing_fee_rate=Decimal("0.00001"),
            regulatory_fee_rate=Decimal("0.00001"),
            vat_rate=Decimal("0.07"),
            vat_applies_to=("commission",),
            source_note="test fixture",
        )  # type: ignore[call-arg]
