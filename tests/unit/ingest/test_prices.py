"""Tests for EOD price ingest — idempotency, transform correctness, resumability (B1)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest

from mqf.data.ingest.prices import _load, _resolve_symbols, _transform, ingest_prices
from mqf.data.sources.base import RawPayload
from mqf.data.store.schema import create_store, get_connection

# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_price_frame(
    symbol: str = "PTT",
    trade_date: date = date(2024, 1, 2),
    close: float = 38.0,
    source: str = "yfinance",
) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "symbol": [symbol],
            "trade_date": [trade_date],
            "open": [37.0],
            "high": [39.0],
            "low": [36.5],
            "close": [close],
            "prev_close": [None],
            "volume": [1_000_000],
            "value_thb": [None],
            "trades": [None],
            "is_halted": [False],
            "ceiling": [None],
            "floor": [None],
            "source": [source],
            "knowledge_date": [trade_date],
            "ingested_at": [datetime.now(UTC)],
        }
    )


# ── Transform ─────────────────────────────────────────────────────────────────

def test_transform_sets_knowledge_date_equal_to_trade_date():
    raw = pl.DataFrame(
        {
            "symbol": ["PTT"],
            "trade_date": [date(2024, 1, 2)],
            "open": [37.0],
            "high": [39.0],
            "low": [36.5],
            "close": [38.0],
            "adj_close": [38.0],
            "volume": [1_000_000],
        }
    )
    result = _transform(raw, "yfinance")
    assert result["knowledge_date"][0] == result["trade_date"][0]


def test_transform_drops_adj_close():
    raw = pl.DataFrame(
        {
            "symbol": ["PTT"],
            "trade_date": [date(2024, 1, 2)],
            "close": [38.0],
            "adj_close": [37.5],
        }
    )
    result = _transform(raw, "yfinance")
    assert "adj_close" not in result.columns


def test_transform_adds_is_halted_default_false():
    raw = pl.DataFrame(
        {"symbol": ["PTT"], "trade_date": [date(2024, 1, 2)], "close": [38.0]}
    )
    result = _transform(raw, "yfinance")
    assert "is_halted" in result.columns
    assert result["is_halted"][0] is False


def test_transform_empty_frame_returns_schema_frame():
    raw = pl.DataFrame(schema={"symbol": pl.Utf8, "trade_date": pl.Date, "close": pl.Float64})
    result = _transform(raw, "yfinance")
    assert result.height == 0
    assert "knowledge_date" in result.columns


# ── Idempotency ───────────────────────────────────────────────────────────────

def test_load_idempotent_same_window(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)

    frame = _make_price_frame()
    start = date(2024, 1, 1)
    end = date(2024, 1, 31)

    with get_connection(db, read_only=False) as conn:
        _load(conn, frame, "yfinance", start, end)
        count_first = conn.execute("SELECT count(*) FROM fact_price_eod").fetchone()[0]

    with get_connection(db, read_only=False) as conn:
        _load(conn, frame, "yfinance", start, end)
        count_second = conn.execute("SELECT count(*) FROM fact_price_eod").fetchone()[0]

    assert count_first == 1
    assert count_second == 1  # re-run must not duplicate


def test_load_replaces_existing_rows_for_same_window(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)

    frame_v1 = _make_price_frame(close=38.0)
    frame_v2 = _make_price_frame(close=40.0)
    start = date(2024, 1, 1)
    end = date(2024, 1, 31)

    with get_connection(db, read_only=False) as conn:
        _load(conn, frame_v1, "yfinance", start, end)

    with get_connection(db, read_only=False) as conn:
        _load(conn, frame_v2, "yfinance", start, end)
        close_val = conn.execute("SELECT close FROM fact_price_eod").fetchone()[0]

    assert float(close_val) == pytest.approx(40.0)


def test_load_does_not_touch_different_source(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)

    frame_yf = _make_price_frame(source="yfinance")
    frame_alt = _make_price_frame(source="other_source")
    start = date(2024, 1, 1)
    end = date(2024, 1, 31)

    with get_connection(db, read_only=False) as conn:
        _load(conn, frame_alt, "other_source", start, end)

    with get_connection(db, read_only=False) as conn:
        _load(conn, frame_yf, "yfinance", start, end)
        count = conn.execute("SELECT count(*) FROM fact_price_eod").fetchone()[0]

    assert count == 2  # both sources survive


def test_load_empty_frame_returns_zero(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)

    with get_connection(db, read_only=False) as conn:
        rows = _load(
            conn,
            pl.DataFrame(schema={"symbol": pl.Utf8, "trade_date": pl.Date}),
            "yfinance",
            date(2024, 1, 1),
            date(2024, 1, 31),
        )
    assert rows == 0


# ── knowledge_date invariant ──────────────────────────────────────────────────

def test_knowledge_date_equals_trade_date_in_store(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    frame = _make_price_frame(trade_date=date(2024, 3, 15))

    with get_connection(db, read_only=False) as conn:
        _load(conn, frame, "yfinance", date(2024, 3, 1), date(2024, 3, 31))
        row = conn.execute(
            "SELECT trade_date, knowledge_date FROM fact_price_eod"
        ).fetchone()

    assert row[0] == row[1], "knowledge_date must equal trade_date (B1 req 4)"


# ── Halt flag ─────────────────────────────────────────────────────────────────

def test_halt_flag_stored_correctly(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)

    frame = _make_price_frame()
    frame = frame.with_columns(pl.lit(True).alias("is_halted"))

    with get_connection(db, read_only=False) as conn:
        _load(conn, frame, "yfinance", date(2024, 1, 1), date(2024, 1, 31))
        halted = conn.execute("SELECT is_halted FROM fact_price_eod").fetchone()[0]

    assert halted is True


# ── _resolve_symbols ──────────────────────────────────────────────────────────

def test_resolve_symbols_uses_explicit_list_when_given(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    with get_connection(db, read_only=False) as conn:
        assert _resolve_symbols(conn, ["PTT", "AOT"]) == ["PTT", "AOT"]


def test_resolve_symbols_falls_back_to_security_master(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    with get_connection(db, read_only=False) as conn:
        conn.execute(
            "INSERT INTO dim_security (symbol, board, source, knowledge_date, ingested_at) "
            "VALUES ('PTT', 'SET', 'csv_import', ?, now())",
            [date(2024, 1, 1)],
        )
        assert _resolve_symbols(conn, None) == ["PTT"]


# ── value_thb derivation (close * volume when null) ────────────────────────────

def test_transform_derives_value_thb_when_null():
    raw = pl.DataFrame(
        {
            "symbol": ["PTT"],
            "trade_date": [date(2024, 1, 2)],
            "close": [38.0],
            "volume": [1_000_000],
            "value_thb": [None],
        }
    )
    result = _transform(raw, "yfinance")
    assert float(result["value_thb"][0]) == pytest.approx(38.0 * 1_000_000)


def test_transform_keeps_explicit_value_thb():
    raw = pl.DataFrame(
        {
            "symbol": ["PTT"],
            "trade_date": [date(2024, 1, 2)],
            "close": [38.0],
            "volume": [1_000_000],
            "value_thb": [999.0],
        }
    )
    result = _transform(raw, "yfinance")
    assert float(result["value_thb"][0]) == pytest.approx(999.0)


# ── ingest_prices (end-to-end) ─────────────────────────────────────────────────

def _raw_fetch_frame(symbol: str = "PTT", trade_date: date = date(2024, 1, 2)) -> pl.DataFrame:
    """A raw (pre-`_transform`) frame shaped like a yfinance adapter payload."""
    return pl.DataFrame(
        {
            "symbol": [symbol],
            "trade_date": [trade_date],
            "open": [37.0],
            "high": [39.0],
            "low": [36.5],
            "close": [38.0],
            "adj_close": [38.0],
            "prev_close": [None],
            "volume": [1_000_000],
            "value_thb": [None],
            "trades": [None],
            "is_halted": [False],
            "ceiling": [None],
            "floor": [None],
        }
    )


def _cfg(tmp_path: Path, **overrides):
    from mqf.config import load_config

    base = {"paths": {"store": str(tmp_path / "store.duckdb"), "lake": str(tmp_path / "lake")}}
    base.update(overrides)
    return load_config(overrides=base)


def test_ingest_prices_raises_when_source_disabled(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path, ingest={"prices_primary": "not_a_real_source"})
    with get_connection(db, read_only=False) as conn:
        with pytest.raises(ValueError, match="not enabled"):
            ingest_prices(cfg, conn)


def test_ingest_prices_no_symbols_returns_early(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)
    with get_connection(db, read_only=False) as conn:
        result = ingest_prices(cfg, conn, symbols=[])
    assert result.rows_written == 0
    assert result.symbols_fetched == []


def test_ingest_prices_dry_run_writes_nothing(tmp_path: Path):
    from unittest.mock import patch

    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)
    fake_payload = RawPayload(
        source_id="yfinance",
        dataset="prices",
        fetch_date=date(2024, 1, 1),
        frame=_raw_fetch_frame(),
        metadata={"symbols_empty": []},
    )
    with patch(
        "mqf.data.ingest.prices.YFinancePriceAdapter.fetch",
        return_value=fake_payload,
    ):
        with get_connection(db, read_only=False) as conn:
            result = ingest_prices(cfg, conn, symbols=["PTT"], dry_run=True)
            count = conn.execute("SELECT count(*) FROM fact_price_eod").fetchone()[0]

    assert result.dry_run is True
    assert result.rows_written == 0
    assert count == 0


def test_ingest_prices_full_flow_writes_rows_and_warns_on_empty_symbols(tmp_path: Path):
    from unittest.mock import patch

    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)
    fake_payload = RawPayload(
        source_id="yfinance",
        dataset="prices",
        fetch_date=date(2024, 1, 1),
        frame=_raw_fetch_frame(),
        metadata={"symbols_empty": ["AOT"]},
    )
    with patch(
        "mqf.data.ingest.prices.YFinancePriceAdapter.fetch",
        return_value=fake_payload,
    ):
        with get_connection(db, read_only=False) as conn:
            result = ingest_prices(cfg, conn, symbols=["PTT", "AOT"], full=True)

    assert result.rows_written == 1
    assert result.symbols_empty == ["AOT"]


def test_ingest_prices_incremental_uses_last_max_date_minus_correction_window(tmp_path: Path):
    from unittest.mock import patch

    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)

    with get_connection(db, read_only=False) as conn:
        frame = _make_price_frame(trade_date=date(2024, 1, 10))
        _load(conn, frame, "yfinance", date(2024, 1, 1), date(2024, 1, 31))

    captured: dict = {}

    def _fake_fetch(self, symbols, start, end):
        captured["start"] = start
        return RawPayload(
            source_id="yfinance", dataset="prices", fetch_date=date(2024, 1, 1),
            frame=_raw_fetch_frame(),
            metadata={"symbols_empty": []},
        )

    with patch("mqf.data.ingest.prices.YFinancePriceAdapter.fetch", _fake_fetch):
        with get_connection(db, read_only=False) as conn:
            ingest_prices(cfg, conn, symbols=["PTT"])

    assert captured["start"] == date(2024, 1, 10) - timedelta(days=5)


def test_ingest_prices_failure_marks_run_failed(tmp_path: Path):
    from unittest.mock import patch

    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)
    with patch(
        "mqf.data.ingest.prices.YFinancePriceAdapter.fetch",
        side_effect=RuntimeError("boom"),
    ):
        with get_connection(db, read_only=False) as conn:
            with pytest.raises(RuntimeError, match="boom"):
                ingest_prices(cfg, conn, symbols=["PTT"], full=True)
            status = conn.execute(
                "SELECT status FROM meta_ingest_run ORDER BY started_at DESC LIMIT 1"
            ).fetchone()[0]
    assert status == "failed"
