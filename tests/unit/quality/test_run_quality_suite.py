"""End-to-end `run_quality_suite` against the corrupted fixture (C3 acceptance criteria)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

from mqf.config.schema import (
    AppConfig,
    CostConfig,
    MarketConfig,
    PathsConfig,
    RiskConfig,
    SourcesConfig,
    TickBand,
)
from mqf.data.quality.runner import run_quality_suite
from mqf.data.store.schema import get_connection


def _app_config(store_path: Path, runs_path: Path) -> AppConfig:
    return AppConfig(
        paths=PathsConfig(store=store_path, lake=store_path.parent / "raw", runs=runs_path),
        costs=CostConfig(
            commission_rate=Decimal("0.00157"),
            commission_min_thb=Decimal("50"),
            min_commission_basis="per_trade",
            trading_fee_rate=Decimal("0.00005"),
            clearing_fee_rate=Decimal("0.00001"),
            regulatory_fee_rate=Decimal("0.00001"),
            vat_rate=Decimal("0.07"),
            vat_applies_to=("commission",),
            source_note="test",
            verified_on=date(2026, 1, 1),
        ),
        market=MarketConfig(
            board_lot_size=100,
            tick_table=(TickBand(below_thb=Decimal("2"), tick_thb=Decimal("0.01")),),
            price_band_pct=Decimal("0.30"),
            dynamic_band_pct=Decimal("0.10"),
            source_note="test",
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


def test_run_quality_suite_populates_meta_quality_issue_and_reports(
    corrupted_store: Path, tmp_path: Path
) -> None:
    cfg = _app_config(corrupted_store, tmp_path / "runs")
    result = run_quality_suite(cfg)

    assert len(result.issues) > 0
    assert result.has_unwaived_at_or_above("error") is True

    with get_connection(corrupted_store, read_only=True) as conn:
        count = conn.execute("SELECT count(*) FROM meta_quality_issue").fetchone()[0]
    assert count == len(result.issues)

    assert (result.report_dir / "report.md").exists()
    assert (result.report_dir / "report.json").exists()
