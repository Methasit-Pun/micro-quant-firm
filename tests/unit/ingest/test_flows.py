"""Tests for investor flow ingest — normalisation, idempotency, net consistency (B4)."""

from __future__ import annotations

from datetime import UTC, date, timedelta
from pathlib import Path

import polars as pl
import pytest

from mqf.data.ingest.flows import (
    _check_net_consistency,
    _load,
    _transform,
    ingest_flows,
    ingest_flows_from_frame,
)
from mqf.data.sources.base import RawPayload
from mqf.data.sources.csv_flow_adapter import (
    CSVFlowAdapter,
    _is_wide_format,
    _normalise_columns,
    _wide_to_long,
)
from mqf.data.store.schema import create_store, get_connection

# ── CSV adapter: wide-format detection & parsing ──────────────────────────────

def test_wide_format_detected():
    df = pl.DataFrame(
        {"date": ["2024-01-02"], "foreign_buy": [1e9], "foreign_sell": [8e8]}
    )
    assert _is_wide_format(_normalise_columns(df))


def test_long_format_not_detected_as_wide():
    df = pl.DataFrame(
        {"trade_date": ["2024-01-02"], "investor_type": ["FOREIGN"],
         "buy_value_thb": [1e9], "sell_value_thb": [8e8]}
    )
    assert not _is_wide_format(_normalise_columns(df))


def test_wide_to_long_produces_one_row_per_type():
    df = _normalise_columns(
        pl.DataFrame(
            {
                "date": ["2024-01-02"],
                "foreign_buy": [1_000_000.0],
                "foreign_sell": [800_000.0],
                "retail_buy": [500_000.0],
                "retail_sell": [600_000.0],
            }
        )
    )
    result = _wide_to_long(df, "SET")
    types = set(result["investor_type"].to_list())
    assert "FOREIGN" in types
    assert "RETAIL" in types


def test_wide_to_long_net_is_buy_minus_sell():
    df = _normalise_columns(
        pl.DataFrame(
            {
                "date": ["2024-01-02"],
                "foreign_buy": [1_000_000.0],
                "foreign_sell": [800_000.0],
            }
        )
    )
    result = _wide_to_long(df, "SET")
    foreign = result.filter(pl.col("investor_type") == "FOREIGN")
    assert float(foreign["net_value_thb"][0]) == pytest.approx(200_000.0)


def test_million_unit_multiplier(tmp_path: Path):
    csv_content = "date,foreign_buy,foreign_sell\n2024-01-02,1.5,1.0\n"
    csv_path = tmp_path / "flows.csv"
    csv_path.write_text(csv_content)

    adapter = CSVFlowAdapter(value_unit="million", market="SET")
    payload = adapter.fetch(date(2024, 1, 1), date(2024, 1, 31), csv_path=csv_path)

    foreign = payload.frame.filter(pl.col("investor_type") == "FOREIGN")
    assert float(foreign["buy_value_thb"][0]) == pytest.approx(1_500_000.0)


# ── Transform ─────────────────────────────────────────────────────────────────

def test_transform_adds_knowledge_date_equal_to_trade_date():
    frame = pl.DataFrame(
        {
            "trade_date": [date(2024, 1, 2)],
            "investor_type": ["FOREIGN"],
            "buy_value_thb": [1e6],
            "sell_value_thb": [8e5],
            "net_value_thb": [2e5],
            "market": ["SET"],
        }
    )
    result = _transform(frame)
    assert result["knowledge_date"][0] == date(2024, 1, 2)


def test_transform_adds_source_label_null_when_missing():
    frame = pl.DataFrame(
        {
            "trade_date": [date(2024, 1, 2)],
            "investor_type": ["FOREIGN"],
            "buy_value_thb": [1e6],
            "sell_value_thb": [8e5],
            "net_value_thb": [2e5],
            "market": ["SET"],
        }
    )
    result = _transform(frame)
    assert "source_label" in result.columns


# ── Net consistency check ─────────────────────────────────────────────────────

def test_net_consistency_check_passes_for_correct_data():
    from unittest.mock import patch

    import mqf.data.ingest.flows as flows_mod

    frame = pl.DataFrame(
        {
            "buy_value_thb": [1_000_000.0],
            "sell_value_thb": [800_000.0],
            "net_value_thb": [200_000.0],
        }
    )
    with patch.object(flows_mod.logger, "warning") as mock_warn:
        _check_net_consistency(frame)
        assert not mock_warn.called


def test_net_consistency_check_warns_for_large_deviation():
    from unittest.mock import patch

    import mqf.data.ingest.flows as flows_mod

    frame = pl.DataFrame(
        {
            "buy_value_thb": [1_000_000.0],
            "sell_value_thb": [800_000.0],
            "net_value_thb": [100_000.0],  # should be 200_000 — off by 100k
        }
    )
    with patch.object(flows_mod.logger, "warning") as mock_warn:
        _check_net_consistency(frame)
        assert mock_warn.called
        event = mock_warn.call_args[0][0]
        assert "inconsistency" in event


# ── Load idempotency ──────────────────────────────────────────────────────────

def _make_flow_frame(
    trade_date: date = date(2024, 1, 2), buy: float = 1e6, sell: float = 8e5
) -> pl.DataFrame:
    from datetime import datetime
    return pl.DataFrame(
        {
            "trade_date": [trade_date],
            "investor_type": ["FOREIGN"],
            "buy_value_thb": [buy],
            "sell_value_thb": [sell],
            "net_value_thb": [buy - sell],
            "market": ["SET"],
            "source_label": [None],
            "knowledge_date": [trade_date],
            "ingested_at": [datetime.now(UTC)],
        }
    )


def test_load_idempotent(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)

    frame = _make_flow_frame()
    with get_connection(db, read_only=False) as conn:
        _load(conn, frame, date(2024, 1, 1), date(2024, 1, 31), "SET")
        _load(conn, frame, date(2024, 1, 1), date(2024, 1, 31), "SET")
        count = conn.execute("SELECT count(*) FROM fact_investor_flow").fetchone()[0]

    assert count == 1


def test_load_replaces_rows_in_window(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)

    frame_v1 = _make_flow_frame(buy=1e6)
    frame_v2 = _make_flow_frame(buy=2e6)

    with get_connection(db, read_only=False) as conn:
        _load(conn, frame_v1, date(2024, 1, 1), date(2024, 1, 31), "SET")

    with get_connection(db, read_only=False) as conn:
        _load(conn, frame_v2, date(2024, 1, 1), date(2024, 1, 31), "SET")
        val = conn.execute("SELECT buy_value_thb FROM fact_investor_flow").fetchone()[0]

    assert float(val) == pytest.approx(2e6)


def test_load_empty_frame_returns_zero(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)

    empty = pl.DataFrame(schema={"trade_date": pl.Date, "investor_type": pl.Utf8,
                                  "buy_value_thb": pl.Float64, "sell_value_thb": pl.Float64,
                                  "net_value_thb": pl.Float64, "market": pl.Utf8,
                                  "source_label": pl.Utf8, "knowledge_date": pl.Date,
                                  "ingested_at": pl.Datetime})
    with get_connection(db, read_only=False) as conn:
        rows = _load(conn, empty, date(2024, 1, 1), date(2024, 1, 31), "SET")

    assert rows == 0


# ── ingest_flows_from_frame ───────────────────────────────────────────────────

def test_ingest_flows_from_frame_stores_data(tmp_path: Path):
    db = tmp_path / "store.duckdb"
    create_store(db)

    frame = pl.DataFrame(
        {
            "trade_date": [date(2024, 2, 1)],
            "investor_type": ["INSTITUTION"],
            "buy_value_thb": [500_000.0],
            "sell_value_thb": [300_000.0],
            "net_value_thb": [200_000.0],
            "market": ["SET"],
        }
    )

    with get_connection(db, read_only=False) as conn:
        rows = ingest_flows_from_frame(frame, conn)

    assert rows == 1


def test_unit_conversion_multiplies_correctly(tmp_path: Path):
    csv_content = (
        "date,foreign_buy,foreign_sell,retail_buy,retail_sell\n"
        "2024-01-02,100.0,80.0,50.0,60.0\n"
        "2024-01-03,120.0,90.0,55.0,65.0\n"
    )
    csv_path = tmp_path / "flows.csv"
    csv_path.write_text(csv_content)

    adapter = CSVFlowAdapter(value_unit="million")
    payload = adapter.fetch(date(2024, 1, 1), date(2024, 1, 31), csv_path=csv_path)

    foreign = payload.frame.filter(pl.col("investor_type") == "FOREIGN")
    assert float(foreign["buy_value_thb"][0]) == pytest.approx(100_000_000.0)


# ── ingest_flows (end-to-end) ──────────────────────────────────────────────────

def _cfg(tmp_path: Path, **overrides):
    from mqf.config import load_config

    base = {"paths": {"store": str(tmp_path / "store.duckdb"), "lake": str(tmp_path / "lake")}}
    base.update(overrides)
    return load_config(overrides=base)


def _fake_flow_payload(trade_date: date = date(2024, 1, 15)) -> RawPayload:
    frame = pl.DataFrame(
        {
            "trade_date": [trade_date],
            "investor_type": ["FOREIGN"],
            "buy_value_thb": [1_000_000.0],
            "sell_value_thb": [800_000.0],
            "net_value_thb": [200_000.0],
            "market": ["SET"],
        }
    )
    return RawPayload(
        source_id="csv_import",
        dataset="investor_flow",
        fetch_date=date(2024, 1, 1),
        frame=frame,
        metadata={"path": "flows.csv"},
    )


def test_ingest_flows_dry_run_writes_nothing(tmp_path: Path):
    from unittest.mock import patch

    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)
    with patch(
        "mqf.data.ingest.flows.CSVFlowAdapter.fetch",
        return_value=_fake_flow_payload(),
    ):
        with get_connection(db, read_only=False) as conn:
            result = ingest_flows(cfg, conn, full=True, dry_run=True)
            count = conn.execute("SELECT count(*) FROM fact_investor_flow").fetchone()[0]

    assert result.dry_run is True
    assert result.rows_written == 0
    assert count == 0


def test_ingest_flows_full_flow_writes_rows(tmp_path: Path):
    from unittest.mock import patch

    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)
    with patch(
        "mqf.data.ingest.flows.CSVFlowAdapter.fetch",
        return_value=_fake_flow_payload(),
    ):
        with get_connection(db, read_only=False) as conn:
            result = ingest_flows(cfg, conn, full=True)

    assert result.rows_written == 1
    assert result.dry_run is False


def test_ingest_flows_writes_parquet_to_lake(tmp_path: Path):
    from unittest.mock import patch

    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)
    with patch(
        "mqf.data.ingest.flows.CSVFlowAdapter.fetch",
        return_value=_fake_flow_payload(),
    ):
        with get_connection(db, read_only=False) as conn:
            ingest_flows(cfg, conn, full=True)

    parquet_files = list((tmp_path / "lake").rglob("*.parquet"))
    assert len(parquet_files) == 1


def test_ingest_flows_incremental_uses_last_max_date_minus_correction_window(tmp_path: Path):
    from unittest.mock import patch

    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)

    with get_connection(db, read_only=False) as conn:
        frame = _make_flow_frame(trade_date=date(2024, 1, 10))
        _load(conn, frame, date(2024, 1, 1), date(2024, 1, 31), "SET")

    captured: dict = {}

    def _fake_fetch(self, start, end, csv_path=None):
        captured["start"] = start
        return _fake_flow_payload()

    with patch("mqf.data.ingest.flows.CSVFlowAdapter.fetch", _fake_fetch):
        with get_connection(db, read_only=False) as conn:
            ingest_flows(cfg, conn)

    assert captured["start"] == date(2024, 1, 10) - timedelta(days=5)


def test_ingest_flows_no_data_returns_empty_result_and_finishes_run(tmp_path: Path):
    from unittest.mock import patch

    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)
    empty_payload = RawPayload(
        source_id="csv_import",
        dataset="investor_flow",
        fetch_date=date(2024, 1, 1),
        frame=pl.DataFrame(
            schema={
                "trade_date": pl.Date, "investor_type": pl.Utf8,
                "buy_value_thb": pl.Float64, "sell_value_thb": pl.Float64,
                "net_value_thb": pl.Float64, "market": pl.Utf8,
            }
        ),
        metadata={"path": None},
    )
    with patch("mqf.data.ingest.flows.CSVFlowAdapter.fetch", return_value=empty_payload):
        with get_connection(db, read_only=False) as conn:
            result = ingest_flows(cfg, conn, full=True)
            status = conn.execute(
                "SELECT status FROM meta_ingest_run ORDER BY started_at DESC LIMIT 1"
            ).fetchone()[0]

    assert result.rows_written == 0
    assert status == "completed"


def test_ingest_flows_since_param_overrides_default(tmp_path: Path):
    from unittest.mock import patch

    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)

    captured: dict = {}

    def _fake_fetch(self, start, end, csv_path=None):
        captured["start"] = start
        return _fake_flow_payload()

    with patch("mqf.data.ingest.flows.CSVFlowAdapter.fetch", _fake_fetch):
        with get_connection(db, read_only=False) as conn:
            ingest_flows(cfg, conn, since=date(2024, 5, 1))

    assert captured["start"] == date(2024, 5, 1)


def test_ingest_flows_no_prior_data_uses_history_start(tmp_path: Path):
    from unittest.mock import patch

    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)

    captured: dict = {}

    def _fake_fetch(self, start, end, csv_path=None):
        captured["start"] = start
        return _fake_flow_payload()

    with patch("mqf.data.ingest.flows.CSVFlowAdapter.fetch", _fake_fetch):
        with get_connection(db, read_only=False) as conn:
            ingest_flows(cfg, conn)

    assert captured["start"] == cfg.ingest.history_start


def test_ingest_flows_from_frame_empty_returns_zero():
    empty = pl.DataFrame(
        schema={
            "trade_date": pl.Date, "investor_type": pl.Utf8,
            "buy_value_thb": pl.Float64, "sell_value_thb": pl.Float64,
            "net_value_thb": pl.Float64, "market": pl.Utf8,
        }
    )
    import duckdb

    with duckdb.connect(":memory:") as conn:
        assert ingest_flows_from_frame(empty, conn) == 0


def test_transform_adds_market_default_when_missing():
    frame = pl.DataFrame(
        {
            "trade_date": [date(2024, 1, 2)],
            "investor_type": ["FOREIGN"],
            "buy_value_thb": [1e6],
            "sell_value_thb": [8e5],
            "net_value_thb": [2e5],
        }
    )
    result = _transform(frame)
    assert result["market"][0] == "SET"


def test_ingest_flows_failure_marks_run_failed(tmp_path: Path):
    from unittest.mock import patch

    db = tmp_path / "store.duckdb"
    create_store(db)
    cfg = _cfg(tmp_path)
    with patch(
        "mqf.data.ingest.flows.CSVFlowAdapter.fetch",
        side_effect=RuntimeError("boom"),
    ):
        with get_connection(db, read_only=False) as conn:
            with pytest.raises(RuntimeError, match="boom"):
                ingest_flows(cfg, conn, full=True)
            status = conn.execute(
                "SELECT status FROM meta_ingest_run ORDER BY started_at DESC LIMIT 1"
            ).fetchone()[0]
    assert status == "failed"
