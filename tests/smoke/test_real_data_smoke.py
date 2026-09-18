"""Real-data smoke test: ingest actual SET prices, run a reference backtest.

Why this exists: the engine's unit and golden tests all run against small,
hand-built synthetic fixtures (a handful of symbols, a few dozen rows, no
gaps). Real data is messier -- missing sessions, thin names, NaNs, halts,
symbols that return nothing -- and that mess is exactly what has caused
production bugs synthetic fixtures never touched (see the `trade_date`/`date`
column-name mismatch and the `per_day` commission silent-undercharge bug,
both only found once something exercised a real, non-mocked store end to
end). Green unit tests on synthetic data are not evidence this pipeline
works; this test is.

This is deliberately NOT part of the default `pytest` run (see the `smoke`
marker in pyproject.toml) -- it makes a real network call to Yahoo Finance
for ~30 symbols over ~2 years, which is slow and occasionally flaky in a way
a unit test must never be. It runs via `make smoke` and as its own required
CI job (see .github/workflows/ci.yml), so a broken pipeline cannot merge,
but a fast `pytest` loop during development is unaffected.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest

import mqf.features  # noqa: F401 -- populates the feature registry
from mqf.backtest.engine import run_backtest
from mqf.backtest.types import DateWindow
from mqf.config import load_config
from mqf.data.ingest.calendar import ingest_calendar
from mqf.data.ingest.prices import ingest_prices
from mqf.data.ingest.security_master import ingest_security_master_from_frame
from mqf.data.store.reader import DuckDBAsOfReader
from mqf.data.store.schema import create_store, get_connection
from mqf.strategy.loader import load_spec
from mqf.strategy.signal import build_signal_fn
from mqf.strategy.spec import validate_spec_against_registry
from mqf.universe.builder import UniverseConfig, build_universe

pytestmark = [pytest.mark.smoke, pytest.mark.integration]

_REPO_ROOT = Path(__file__).resolve().parents[2]

# ~30 real, currently-liquid SET large/mid-cap symbols. Chosen only to be
# real and liquid enough to reliably return data for a smoke test -- this is
# not a universe recommendation and has no bearing on Q1/Q2 (see
# docs/PRD.md open questions and docs/DATA-LIMITATIONS.md).
_SMOKE_SYMBOLS = [
    "PTT", "AOT", "CPALL", "ADVANC", "SCB", "KBANK", "BBL", "SCC", "CPN", "BDMS",
    "TRUE", "DELTA", "GULF", "IVL", "TOP", "BANPU", "TU", "MINT", "CENTEL", "HMPRO",
    "GLOBAL", "EGCO", "RATCH", "BEM", "AWC", "OSP", "CBG", "KTC", "TIDLOR", "PTTEP",
]
_MIN_SYMBOLS_WITH_DATA = 25  # out of 30 -- tolerate a few thin/rate-limited names,
# but not silent mass failure (e.g. Yahoo blocking the whole batch would look
# like "0 rows" everywhere and must fail loudly, not pass with an empty universe).

_HISTORY_YEARS = 2


def _security_master_frame() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "symbol": _SMOKE_SYMBOLS,
            "board": ["SET"] * len(_SMOKE_SYMBOLS),
            "listing_date": [date(2010, 1, 1)] * len(_SMOKE_SYMBOLS),
            "delisting_date": [None] * len(_SMOKE_SYMBOLS),
        }
    )


@pytest.fixture(scope="module")
def real_data_store(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, DateWindow]:
    """Ingest ~2 years of real EOD prices for ~30 SET symbols into a fresh store."""
    tmp_path = tmp_path_factory.mktemp("smoke_store")
    db_path = tmp_path / "smoke.duckdb"
    create_store(db_path)

    end = date.today()
    start = end - timedelta(days=365 * _HISTORY_YEARS)

    cfg = load_config(overrides={"paths": {"store": str(db_path)}})

    with get_connection(db_path, read_only=False) as conn:
        ingest_security_master_from_frame(
            _security_master_frame(), conn, knowledge_date=date(2010, 1, 1)
        )
        result = ingest_prices(cfg, conn, since=start, symbols=_SMOKE_SYMBOLS)
        ingest_calendar(cfg, conn)

    n_with_data = len(set(result.symbols_fetched) - set(result.symbols_empty))
    assert n_with_data >= _MIN_SYMBOLS_WITH_DATA, (
        f"only {n_with_data}/{len(_SMOKE_SYMBOLS)} smoke symbols returned real price "
        f"data (empty: {result.symbols_empty}) -- this smoke test exists specifically "
        "to catch mass ingestion failure that a synthetic fixture would never show; "
        "treat this as a real ingest/network problem, not something to loosen the "
        "threshold around."
    )
    assert result.rows_written > 0, "real price ingest wrote zero rows"

    return db_path, DateWindow(start=start, end=end)


def test_reference_backtest_runs_end_to_end_on_real_data(
    real_data_store: tuple[Path, DateWindow], tmp_path: Path
) -> None:
    """`reversal_midcap` (E6's plausible reference strategy) against real ingested data.

    This is the documented smoke test from docs/tasks/E6-reference-strategy.md
    requirement 4, run against real data rather than the committed synthetic
    regression fixture -- the two are complementary, not redundant: the
    regression fixture pins exact numbers for engine-change detection, this
    proves the whole ingest -> universe -> features -> engine path survives
    contact with data nobody hand-crafted to be clean.
    """
    db_path, window = real_data_store
    cfg = load_config(overrides={"paths": {"store": str(db_path)}})

    spec = load_spec(_REPO_ROOT / "specs" / "reference" / "reversal_midcap.yaml")
    validate_spec_against_registry(spec)

    reader = DuckDBAsOfReader(db_path, read_only=True)

    ucfg_preset = cfg.universes["liquid_set"]
    ucfg = UniverseConfig(
        min_adv_thb=ucfg_preset.min_adv_thb,
        adv_window=ucfg_preset.adv_window,
        min_price_thb=ucfg_preset.min_price_thb,
        max_price_thb=ucfg_preset.max_price_thb,
        boards=ucfg_preset.boards,
        index_member=ucfg_preset.index_member,
        min_listing_days=ucfg_preset.min_listing_days,
        exclude_halted=ucfg_preset.exclude_halted,
        max_symbols=ucfg_preset.max_symbols,
    )
    universe_result = build_universe(reader, ucfg, window.start)

    compiled_signal_fn = build_signal_fn(spec)

    def signal_fn(
        symbols: list[str], as_of: date, prices_df: pl.DataFrame, params: dict
    ) -> pl.DataFrame:
        candidates = [s for s in symbols if s in universe_result.symbols]
        return compiled_signal_fn(candidates, as_of, prices_df, params)

    artifact = run_backtest(
        spec=spec,
        window=window,
        cfg=cfg.backtest,
        execution_cfg=cfg.execution,
        cost_cfg=cfg.costs,
        market_cfg=cfg.market,
        risk_cfg=cfg.risk,
        sizing_cfg=cfg.risk.sizing,
        ledger_cfg=cfg.ledger,
        tax_cfg=cfg.tax,
        reader=reader,
        runs_dir=tmp_path / "runs",
        signal_fn=signal_fn,
    )

    filled = [b for b in artifact.blotter if b.get("fill_qty", 0) and b["fill_qty"] > 0]
    assert filled, (
        "reference strategy produced zero real fills against ~2 years of real data "
        "for ~30 liquid symbols -- either the universe, features, or execution path "
        "is broken, or the reference spec no longer matches real market structure"
    )
    traded_symbols = {b["symbol"] for b in filled}
    assert len(traded_symbols) > 1, "all real fills concentrated in a single symbol"

    assert len(artifact.equity_curve) > 0
    metrics = artifact.metrics
    assert metrics["final_nav"] not in (None, "nan"), "final NAV is missing or NaN"
    assert float(metrics["final_nav"]) > 0, "final NAV is not positive"

    assert (artifact.run_dir / "metrics.json").exists()
    assert (artifact.run_dir / "equity_curve.parquet").exists()
    assert (artifact.run_dir / "blotter.parquet").exists()
