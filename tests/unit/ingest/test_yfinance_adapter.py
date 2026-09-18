"""Tests for the yfinance source adapters (B1/B2/B3).

No real network calls: `_import_yf` is patched with a fake module whose
`download`/`Ticker` are stubbed per test.
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from mqf.data.sources.yfinance_adapter import (
    YFinanceCorporateActionAdapter,
    YFinancePriceAdapter,
    YFinanceSecurityAdapter,
    _extract_actions,
    _pandas_to_polars_price,
    _strip_bk,
    _to_bk,
)

# ── Symbol suffix helpers ──────────────────────────────────────────────────

def test_to_bk_appends_suffix():
    assert _to_bk("PTT") == "PTT.BK"


def test_to_bk_leaves_existing_suffix():
    assert _to_bk("PTT.BK") == "PTT.BK"


def test_strip_bk_removes_suffix():
    assert _strip_bk("PTT.BK") == "PTT"


# ── _pandas_to_polars_price ────────────────────────────────────────────────

def test_pandas_to_polars_price_renames_and_fills_defaults():
    df = pd.DataFrame(
        {
            "trade_date": [pd.Timestamp("2024-01-02")],
            "symbol": ["PTT"],
            "Open": [37.0],
            "High": [39.0],
            "Low": [36.5],
            "Close": [38.0],
            "Adj Close": [38.0],
            "Volume": [1_000_000],
        }
    )
    result = _pandas_to_polars_price(df)
    assert "open" in result.columns
    assert "prev_close" in result.columns
    assert result["prev_close"][0] is None
    assert result["is_halted"][0] is False


def test_pandas_to_polars_price_drops_rows_with_no_close():
    df = pd.DataFrame(
        {
            "trade_date": [pd.Timestamp("2024-01-02"), pd.Timestamp("2024-01-03")],
            "symbol": ["PTT", "PTT"],
            "Open": [37.0, 37.0],
            "High": [39.0, 39.0],
            "Low": [36.5, 36.5],
            "Close": [38.0, None],
            "Volume": [1_000_000, 0],
        }
    )
    result = _pandas_to_polars_price(df)
    assert result.height == 1


# ── YFinancePriceAdapter ──────────────────────────────────────────────────

def test_price_adapter_fetch_requires_symbols():
    adapter = YFinancePriceAdapter()
    with pytest.raises(ValueError, match="explicit symbols"):
        adapter.fetch(None, date(2024, 1, 1), date(2024, 1, 31))


def _multiindex_download_result(tickers: list[str]) -> pd.DataFrame:
    idx = pd.date_range("2024-01-02", periods=1)
    cols = pd.MultiIndex.from_product(
        [["Open", "High", "Low", "Close", "Adj Close", "Volume"], tickers]
    )
    data = [[38.0] * len(cols)]
    return pd.DataFrame(data, index=idx, columns=cols)


def test_price_adapter_fetch_multi_ticker_success():
    result = _multiindex_download_result(["PTT.BK", "AOT.BK"])
    fake_yf = SimpleNamespace(download=MagicMock(return_value=result))
    with patch("mqf.data.sources.yfinance_adapter._import_yf", return_value=fake_yf):
        adapter = YFinancePriceAdapter(batch_size=50)
        payload = adapter.fetch(["PTT", "AOT"], date(2024, 1, 1), date(2024, 1, 31))

    assert set(payload.frame["symbol"].to_list()) == {"PTT", "AOT"}
    assert payload.metadata["symbols_empty"] == []


def test_price_adapter_fetch_marks_empty_batches():
    fake_yf = SimpleNamespace(download=MagicMock(return_value=pd.DataFrame()))
    with patch("mqf.data.sources.yfinance_adapter._import_yf", return_value=fake_yf):
        adapter = YFinancePriceAdapter(batch_size=50)
        payload = adapter.fetch(["PTT"], date(2024, 1, 1), date(2024, 1, 31))

    assert payload.frame.height == 0
    assert payload.metadata["symbols_empty"] == ["PTT"]


def test_price_adapter_fetch_download_error_marks_symbols_empty():
    fake_yf = SimpleNamespace(download=MagicMock(side_effect=RuntimeError("rate limited")))
    with patch("mqf.data.sources.yfinance_adapter._import_yf", return_value=fake_yf):
        adapter = YFinancePriceAdapter(batch_size=50)
        payload = adapter.fetch(["PTT"], date(2024, 1, 1), date(2024, 1, 31))

    assert payload.metadata["symbols_empty"] == ["PTT"]


def test_price_adapter_fetch_batches_and_sleeps_between_batches():
    fake_yf = SimpleNamespace(download=MagicMock(return_value=pd.DataFrame()))
    with patch("mqf.data.sources.yfinance_adapter._import_yf", return_value=fake_yf), \
         patch("mqf.data.sources.yfinance_adapter.time.sleep") as mock_sleep:
        adapter = YFinancePriceAdapter(batch_size=1)
        adapter.fetch(["PTT", "AOT"], date(2024, 1, 1), date(2024, 1, 31))

    assert fake_yf.download.call_count == 2
    mock_sleep.assert_called_once()


# ── YFinanceCorporateActionAdapter ─────────────────────────────────────────

def test_corp_action_adapter_fetch_requires_symbols():
    adapter = YFinanceCorporateActionAdapter()
    with pytest.raises(ValueError, match="explicit symbols"):
        adapter.fetch(None, date(2024, 1, 1), date(2024, 1, 31))


def _fake_ticker(actions_df: pd.DataFrame | None = None, raise_on_actions: bool = False):
    ticker = MagicMock()
    if raise_on_actions:
        type(ticker).actions = property(lambda self: (_ for _ in ()).throw(RuntimeError("boom")))
    else:
        ticker.actions = actions_df
    return ticker


def test_corp_action_adapter_fetch_extracts_splits_and_dividends():
    actions = pd.DataFrame(
        {"Stock Splits": [2.0, 0.0], "Dividends": [0.0, 1.5]},
        index=pd.to_datetime(["2024-02-01", "2024-03-01"]),
    )
    fake_yf = SimpleNamespace(Ticker=MagicMock(return_value=_fake_ticker(actions)))
    with patch("mqf.data.sources.yfinance_adapter._import_yf", return_value=fake_yf), \
         patch("mqf.data.sources.yfinance_adapter.time.sleep"):
        adapter = YFinanceCorporateActionAdapter()
        payload = adapter.fetch(["PTT"], date(2024, 1, 1), date(2024, 12, 31))

    types = set(payload.frame["action_type"].to_list())
    assert types == {"SPLIT", "CASH_DIV"}


def test_corp_action_adapter_fetch_no_symbols_returns_empty_frame():
    fake_yf = SimpleNamespace(Ticker=MagicMock())
    with patch("mqf.data.sources.yfinance_adapter._import_yf", return_value=fake_yf):
        adapter = YFinanceCorporateActionAdapter()
        payload = adapter.fetch([], date(2024, 1, 1), date(2024, 12, 31))

    assert payload.frame.height == 0


def test_corp_action_adapter_fetch_logs_and_continues_on_actions_error():
    fake_yf = SimpleNamespace(Ticker=MagicMock(return_value=_fake_ticker(raise_on_actions=True)))
    with patch("mqf.data.sources.yfinance_adapter._import_yf", return_value=fake_yf), \
         patch("mqf.data.sources.yfinance_adapter.logger.warning") as mock_warn:
        adapter = YFinanceCorporateActionAdapter()
        payload = adapter.fetch(["PTT"], date(2024, 1, 1), date(2024, 12, 31))

    assert payload.frame.height == 0
    assert mock_warn.called


def test_extract_actions_returns_empty_for_none_actions():
    assert _extract_actions(_fake_ticker(None), "PTT", date(2024, 1, 1), date(2024, 12, 31)) == []


def test_extract_actions_skips_dates_outside_window():
    actions = pd.DataFrame(
        {"Stock Splits": [2.0], "Dividends": [0.0]}, index=pd.to_datetime(["2030-01-01"])
    )
    rows = _extract_actions(_fake_ticker(actions), "PTT", date(2024, 1, 1), date(2024, 12, 31))
    assert rows == []


# ── YFinanceSecurityAdapter ────────────────────────────────────────────────

def test_security_adapter_fetch_listed_not_implemented():
    with pytest.raises(NotImplementedError):
        YFinanceSecurityAdapter().fetch_listed()


def test_security_adapter_fetch_delisted_not_implemented():
    with pytest.raises(NotImplementedError):
        YFinanceSecurityAdapter().fetch_delisted()


def test_security_adapter_fetch_info_returns_metadata():
    ticker = MagicMock()
    ticker.info = {"shortName": "PTT PCL", "sector": "Energy", "industry": "Oil & Gas"}
    fake_yf = SimpleNamespace(Ticker=MagicMock(return_value=ticker))
    with patch("mqf.data.sources.yfinance_adapter._import_yf", return_value=fake_yf):
        payload = YFinanceSecurityAdapter().fetch_info(["PTT"])

    assert payload.frame["name_en"][0] == "PTT PCL"
    assert payload.frame["sector"][0] == "Energy"


def test_security_adapter_fetch_info_skips_symbol_on_error():
    fake_yf = SimpleNamespace(Ticker=MagicMock(side_effect=RuntimeError("boom")))
    with patch("mqf.data.sources.yfinance_adapter._import_yf", return_value=fake_yf):
        payload = YFinanceSecurityAdapter().fetch_info(["PTT"])

    assert payload.frame.height == 0
