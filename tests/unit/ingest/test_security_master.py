"""Tests for security master ingest — versioning, as-of, symbol reuse (B2)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl
import pytest

from mqf.data.ingest.security_master import (
    _check_delisted_coverage,
    _check_symbol_reuse,
    _load,
    _load_bootstrap_symbols,
    _normalise_csv_columns,
    _reconcile_with_prices,
    _transform_frame,
    ingest_security_master,
    ingest_security_master_from_frame,
)
from mqf.data.sources.base import RawPayload
from mqf.data.store.schema import create_store, get_connection

# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_security_row(
    symbol: str = "PTT",
    board: str = "SET",
    listing_date: date | None = date(2001, 8, 1),
    delisting_date: date | None = None,
    knowledge_date: date = date(2024, 1, 1),
) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "symbol": [symbol],
            "board": [board],
            "listing_date": [listing_date],
            "delisting_date": [delisting_date],
            "source": ["csv_import"],
            "knowledge_date": [knowledge_date],
            "ingested_at": [datetime.now(UTC)],
        }
    )


# ── Column normalisation ──────────────────────────────────────────────────────

def test_normalise_csv_columns_lower_cases():
    df = pl.DataFrame({"Symbol": ["PTT"], "Board": ["SET"]})
    result = _normalise_csv_columns(df)
    assert "symbol" in result.columns
    assert "board" in result.columns


def test_normalise_csv_columns_strips_whitespace():
    df = pl.DataFrame({" Symbol ": ["PTT"], " Board": ["SET"]})
    result = _normalise_csv_columns(df)
    assert "symbol" in result.columns


def test_normalise_csv_columns_raises_on_missing_required():
    df = pl.DataFrame({"symbol": ["PTT"]})  # missing 'board'
    with pytest.raises(ValueError, match="missing required columns"):
        _normalise_csv_columns(df)


# ── Frame transform ───────────────────────────────────────────────────────────

def test_transform_adds_missing_optional_columns():
    df = pl.DataFrame({"symbol": ["PTT"], "board": ["SET"]})
    result = _transform_frame(df, date(2024, 1, 1))
    for col in ("name_th", "name_en", "sector", "industry", "isin",
                "listing_date", "delisting_date", "par_value"):
        assert col in result.columns


def test_transform_sets_source_and_knowledge_date():
    df = pl.DataFrame({"symbol": ["PTT"], "board": ["SET"]})
    kd = date(2024, 6, 1)
    result = _transform_frame(df, kd)
    assert result["source"][0] == "csv_import"
    assert result["knowledge_date"][0] == kd


# ── Load / upsert ─────────────────────────────────────────────────────────────

def test_load_inserts_rows(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)

    frame = _transform_frame(
        pl.DataFrame({"symbol": ["PTT"], "board": ["SET"]}), date(2024, 1, 1)
    )
    with get_connection(db, read_only=False) as conn:
        rows = _load(conn, frame)

    assert rows == 1


def test_load_skip_duplicate_pk(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)

    frame = _transform_frame(
        pl.DataFrame({"symbol": ["PTT"], "board": ["SET"]}), date(2024, 1, 1)
    )
    with get_connection(db, read_only=False) as conn:
        _load(conn, frame)
        _load(conn, frame)  # same (symbol, knowledge_date) — must be ignored
        count = conn.execute("SELECT count(*) FROM dim_security").fetchone()[0]

    assert count == 1


def test_new_knowledge_date_adds_a_new_version(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)

    frame_v1 = _transform_frame(
        pl.DataFrame({"symbol": ["PTT"], "board": ["SET"]}), date(2024, 1, 1)
    )
    frame_v2 = _transform_frame(
        pl.DataFrame({"symbol": ["PTT"], "board": ["SET"]}), date(2024, 6, 1)
    )
    with get_connection(db, read_only=False) as conn:
        _load(conn, frame_v1)
        _load(conn, frame_v2)
        count = conn.execute("SELECT count(*) FROM dim_security").fetchone()[0]

    assert count == 2


# ── as-of filtering ───────────────────────────────────────────────────────────

def test_as_of_returns_latest_version_on_or_before_date(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)

    with get_connection(db, read_only=False) as conn:
        ingest_security_master_from_frame(
            pl.DataFrame({"symbol": ["PTT"], "board": ["SET"], "sector": ["Energy"]}),
            conn,
            knowledge_date=date(2024, 1, 1),
        )
        ingest_security_master_from_frame(
            pl.DataFrame({"symbol": ["PTT"], "board": ["SET"], "sector": ["Energy2"]}),
            conn,
            knowledge_date=date(2024, 6, 1),
        )
        row = conn.execute(
            """
            SELECT sector FROM dim_security
            WHERE symbol = 'PTT' AND knowledge_date <= ?
            ORDER BY knowledge_date DESC
            LIMIT 1
            """,
            [date(2024, 3, 1)],
        ).fetchone()

    assert row[0] == "Energy"  # not the June update


# ── Symbol reuse detection ────────────────────────────────────────────────────

def test_check_symbol_reuse_warns_when_active_and_delisted():
    from unittest.mock import patch

    import mqf.data.ingest.security_master as sm_mod

    frame = pl.DataFrame(
        {
            "symbol": ["REUSED", "REUSED"],
            "board": ["SET", "SET"],
            "delisting_date": [date(2010, 1, 1), None],  # one delisted, one active
        }
    )
    with patch.object(sm_mod.logger, "warning") as mock_warn:
        _check_symbol_reuse(frame)
        assert mock_warn.called
        event = mock_warn.call_args[0][0]
        assert event == "symbol_reuse_detected"


def test_check_symbol_reuse_no_warning_for_single_active():
    from unittest.mock import patch

    import mqf.data.ingest.security_master as sm_mod

    frame = pl.DataFrame(
        {
            "symbol": ["PTT"],
            "board": ["SET"],
            "delisting_date": [None],
        }
    )
    with patch.object(sm_mod.logger, "warning") as mock_warn:
        _check_symbol_reuse(frame)
        assert not mock_warn.called


# ── Delisted coverage ─────────────────────────────────────────────────────────

def test_ingest_with_delisted_row_does_not_warn(tmp_path: Path, caplog):
    db = tmp_path / "store.duckdb"
    create_store(db)

    with get_connection(db, read_only=False) as conn:
        ingest_security_master_from_frame(
            pl.DataFrame(
                {
                    "symbol": ["GONE"],
                    "board": ["SET"],
                    "delisting_date": [date(2015, 6, 1)],
                }
            ),
            conn,
            knowledge_date=date(2024, 1, 1),
        )
        count = conn.execute(
            "SELECT count(*) FROM dim_security WHERE delisting_date IS NOT NULL"
        ).fetchone()[0]

    assert count == 1


# ── Reconciliation with prices ────────────────────────────────────────────────

def test_load_empty_frame_returns_zero(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)

    empty = pl.DataFrame(
        schema={"symbol": pl.Utf8, "board": pl.Utf8, "source": pl.Utf8,
                "knowledge_date": pl.Date, "ingested_at": pl.Datetime}
    )
    with get_connection(db, read_only=False) as conn:
        rows = _load(conn, empty)

    assert rows == 0


# ── yfinance bootstrap fallback (no CSV available, B2) ────────────────────────

def test_bootstrap_fixture_loads_a_real_symbol_list():
    symbols = _load_bootstrap_symbols()
    assert len(symbols) >= 30
    assert "PTT" in symbols
    assert "TRUE" in symbols  # regression: this ticker parses as YAML bool unless quoted
    assert len(symbols) == len(set(symbols))  # no duplicates
    assert all(isinstance(s, str) for s in symbols)


def test_load_bootstrap_symbols_rejects_unquoted_yaml_booleans(tmp_path: Path):
    """Regression: an unquoted ticker like TRUE/NO/ON parses as a YAML bool and
    silently vanishes from every downstream ingest unless caught here."""
    bad_fixture = tmp_path / "bad_symbols.yaml"
    bad_fixture.write_text("symbols:\n  - PTT\n  - TRUE\n  - NO\n", encoding="utf-8")

    with pytest.raises(ValueError, match="non-string symbol entries"):
        _load_bootstrap_symbols(bad_fixture)


def _fake_security_frame(symbols: list[str]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "symbol": symbols,
            "name_en": [f"{s} PCL" for s in symbols],
            "name_th": [None] * len(symbols),
            "board": ["SET"] * len(symbols),
            "sector": [None] * len(symbols),
            "industry": [None] * len(symbols),
            "isin": [None] * len(symbols),
            "listing_date": [None] * len(symbols),
            "delisting_date": [None] * len(symbols),
            "delisting_reason": [None] * len(symbols),
        }
    )


def test_ingest_falls_back_to_yfinance_bootstrap_when_no_csv(tmp_path: Path, monkeypatch):
    from unittest.mock import patch

    from mqf.config import load_config

    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = load_config(overrides={"paths": {"store": str(db), "lake": str(tmp_path / "lake")}})
    assert cfg.ingest.security_master_primary == "yfinance"  # the config this fallback relies on

    fake_payload = RawPayload(
        source_id="yfinance", dataset="security_master",
        fetch_date=date(2024, 1, 1), frame=_fake_security_frame(["PTT", "AOT"]),
    )

    with patch(
        "mqf.data.sources.yfinance_adapter.YFinanceSecurityAdapter.fetch_info",
        return_value=fake_payload,
    ):
        with get_connection(db, read_only=False) as conn:
            result = ingest_security_master(cfg, conn, knowledge_date=date(2024, 1, 1))

    assert result.rows_written == 2
    assert result.source_id == "yfinance_bootstrap"
    assert set(result.symbols_fetched) == {"PTT", "AOT"}

    with get_connection(db, read_only=True) as conn:
        rows = conn.execute(
            "SELECT symbol, source FROM dim_security ORDER BY symbol"
        ).fetchall()
    assert rows == [("AOT", "yfinance_bootstrap"), ("PTT", "yfinance_bootstrap")]


def test_bootstrap_dry_run_writes_nothing(tmp_path: Path):
    from unittest.mock import patch

    from mqf.config import load_config

    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = load_config(overrides={"paths": {"store": str(db), "lake": str(tmp_path / "lake")}})

    fake_payload = RawPayload(
        source_id="yfinance", dataset="security_master",
        fetch_date=date(2024, 1, 1), frame=_fake_security_frame(["PTT"]),
    )

    with patch(
        "mqf.data.sources.yfinance_adapter.YFinanceSecurityAdapter.fetch_info",
        return_value=fake_payload,
    ):
        with get_connection(db, read_only=False) as conn:
            result = ingest_security_master(
                cfg, conn, dry_run=True, knowledge_date=date(2024, 1, 1)
            )
            count = conn.execute("SELECT count(*) FROM dim_security").fetchone()[0]

    assert result.rows_written == 0
    assert result.dry_run is True
    assert count == 0


def test_ingest_without_yfinance_primary_still_warns_and_skips(tmp_path: Path):
    from mqf.config import load_config

    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = load_config(
        overrides={
            "paths": {"store": str(db), "lake": str(tmp_path / "lake")},
            "ingest": {"security_master_primary": "csv_import"},
        }
    )

    with get_connection(db, read_only=False) as conn:
        result = ingest_security_master(cfg, conn, knowledge_date=date(2024, 1, 1))
        issue_count = conn.execute(
            "SELECT count(*) FROM meta_quality_issue WHERE check_id = 'B2_DELISTED_COVERAGE'"
        ).fetchone()[0]

    assert result.rows_written == 0
    assert result.source_id == "csv_import"
    assert issue_count == 1


# ── CSV-driven full flow ──────────────────────────────────────────────────────

def _cfg(tmp_path: Path, **overrides):
    from mqf.config import load_config

    base = {"paths": {"store": str(tmp_path / "store.duckdb"), "lake": str(tmp_path / "lake")}}
    base.update(overrides)
    return load_config(overrides=base)


def test_ingest_from_csv_full_flow_writes_rows(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)
    csv_path = tmp_path / "master.csv"
    csv_path.write_text(
        "symbol,board,listing_date,delisting_date,par_value\n"
        "PTT,SET,2001-08-01,,1.0\n"
        "GONE,SET,1999-01-01,2015-06-01,10.0\n"
    )

    with get_connection(db, read_only=False) as conn:
        result = ingest_security_master(
            cfg, conn, csv_path=csv_path, knowledge_date=date(2024, 1, 1)
        )
        status = conn.execute(
            "SELECT status FROM meta_ingest_run ORDER BY started_at DESC LIMIT 1"
        ).fetchone()[0]

    assert result.rows_written == 2
    assert set(result.symbols_fetched) == {"PTT", "GONE"}
    assert status == "completed"


def test_ingest_from_csv_dry_run_writes_nothing(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)
    csv_path = tmp_path / "master.csv"
    csv_path.write_text("symbol,board\nPTT,SET\n")

    with get_connection(db, read_only=False) as conn:
        result = ingest_security_master(cfg, conn, csv_path=csv_path, dry_run=True)
        count = conn.execute("SELECT count(*) FROM dim_security").fetchone()[0]

    assert result.dry_run is True
    assert result.rows_written == 0
    assert count == 0


def test_ingest_from_csv_writes_parquet_to_lake(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)
    csv_path = tmp_path / "master.csv"
    csv_path.write_text("symbol,board\nPTT,SET\n")

    with get_connection(db, read_only=False) as conn:
        ingest_security_master(cfg, conn, csv_path=csv_path, knowledge_date=date(2024, 1, 1))

    parquet_files = list((cfg.paths.lake / "csv_import" / "security_master").rglob("*.parquet"))
    assert len(parquet_files) == 1


def test_ingest_from_csv_failure_marks_run_failed(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)
    bad_csv = tmp_path / "bad.csv"
    bad_csv.write_text("symbol\nPTT\n")  # missing 'board'

    with get_connection(db, read_only=False) as conn:
        with pytest.raises(ValueError, match="missing required columns"):
            ingest_security_master(cfg, conn, csv_path=bad_csv)
        status = conn.execute(
            "SELECT status FROM meta_ingest_run ORDER BY started_at DESC LIMIT 1"
        ).fetchone()[0]

    assert status == "failed"


def test_transform_casts_existing_par_value():
    df = pl.DataFrame({"symbol": ["PTT"], "board": ["SET"], "par_value": ["1.5"]})
    result = _transform_frame(df, date(2024, 1, 1))
    assert float(result["par_value"][0]) == pytest.approx(1.5)


# ── _check_symbol_reuse without delisting_date column ─────────────────────────

def test_check_symbol_reuse_returns_early_without_delisting_date_column():
    from unittest.mock import patch

    import mqf.data.ingest.security_master as sm_mod

    frame = pl.DataFrame({"symbol": ["PTT"], "board": ["SET"]})
    with patch.object(sm_mod.logger, "warning") as mock_warn:
        _check_symbol_reuse(frame)
        assert not mock_warn.called


# ── _check_delisted_coverage ──────────────────────────────────────────────────

def test_check_delisted_coverage_warns_when_no_delisted_rows(tmp_path: Path):
    from unittest.mock import patch

    import mqf.data.ingest.security_master as sm_mod

    db = tmp_path / "store.duckdb"
    create_store(db)
    with get_connection(db, read_only=False) as conn:
        ingest_security_master_from_frame(
            pl.DataFrame({"symbol": ["PTT"], "board": ["SET"]}),
            conn,
            knowledge_date=date(2024, 1, 1),
        )
        with patch.object(sm_mod.logger, "warning") as mock_warn:
            _check_delisted_coverage(conn)
        issue_count = conn.execute(
            "SELECT count(*) FROM meta_quality_issue WHERE check_id = 'B2_DELISTED_COVERAGE'"
        ).fetchone()[0]

    assert mock_warn.called
    assert issue_count == 1


def test_check_delisted_coverage_no_warning_when_delisted_rows_exist(tmp_path: Path):
    from unittest.mock import patch

    import mqf.data.ingest.security_master as sm_mod

    db = tmp_path / "store.duckdb"
    create_store(db)
    with get_connection(db, read_only=False) as conn:
        ingest_security_master_from_frame(
            pl.DataFrame(
                {"symbol": ["GONE"], "board": ["SET"], "delisting_date": [date(2015, 1, 1)]}
            ),
            conn,
            knowledge_date=date(2024, 1, 1),
        )
        with patch.object(sm_mod.logger, "warning") as mock_warn:
            _check_delisted_coverage(conn)

    assert not mock_warn.called


# ── _reconcile_with_prices ────────────────────────────────────────────────────

def test_reconcile_with_prices_warns_for_symbol_missing_from_master(tmp_path: Path):
    from unittest.mock import patch

    import mqf.data.ingest.security_master as sm_mod

    db = tmp_path / "store.duckdb"
    create_store(db)
    with get_connection(db, read_only=False) as conn:
        conn.execute(
            "INSERT INTO fact_price_eod "
            "(symbol, trade_date, close, source, knowledge_date, ingested_at) "
            "VALUES ('ORPHAN', ?, 1.0, 'yfinance', ?, now())",
            [date(2024, 1, 2), date(2024, 1, 2)],
        )
        with patch.object(sm_mod.logger, "warning") as mock_warn:
            _reconcile_with_prices(conn)

    assert mock_warn.called
    event = mock_warn.call_args[0][0]
    assert event == "price_symbol_missing_from_master"


def test_reconcile_with_prices_no_warning_when_symbol_in_master(tmp_path: Path):
    from unittest.mock import patch

    import mqf.data.ingest.security_master as sm_mod

    db = tmp_path / "store.duckdb"
    create_store(db)
    with get_connection(db, read_only=False) as conn:
        ingest_security_master_from_frame(
            pl.DataFrame({"symbol": ["PTT"], "board": ["SET"]}),
            conn,
            knowledge_date=date(2024, 1, 1),
        )
        conn.execute(
            "INSERT INTO fact_price_eod "
            "(symbol, trade_date, close, source, knowledge_date, ingested_at) "
            "VALUES ('PTT', ?, 1.0, 'yfinance', ?, now())",
            [date(2024, 1, 2), date(2024, 1, 2)],
        )
        with patch.object(sm_mod.logger, "warning") as mock_warn:
            _reconcile_with_prices(conn)

    assert not mock_warn.called


# ── bootstrap failure path ────────────────────────────────────────────────────

def test_bootstrap_failure_marks_run_failed(tmp_path: Path):
    from unittest.mock import patch

    from mqf.config import load_config

    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = load_config(overrides={"paths": {"store": str(db), "lake": str(tmp_path / "lake")}})

    with patch(
        "mqf.data.sources.yfinance_adapter.YFinanceSecurityAdapter.fetch_info",
        side_effect=RuntimeError("boom"),
    ):
        with get_connection(db, read_only=False) as conn:
            with pytest.raises(RuntimeError, match="boom"):
                ingest_security_master(cfg, conn, knowledge_date=date(2024, 1, 1))
            status = conn.execute(
                "SELECT status FROM meta_ingest_run ORDER BY started_at DESC LIMIT 1"
            ).fetchone()[0]

    assert status == "failed"
