"""TASK003: real yfinance data in place of placeholder implementations.

All tests run offline: yfinance calls are patched with real pandas
DataFrames so column access behaves like the library's output.
"""

from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch

import pandas as pd
import pytest

from personal_finance.data_sources import adapter as adapter_module
from personal_finance.data_sources import services as services_module
from personal_finance.data_sources.adapter import (
    InvalidSymbolError,
    MockAdapter,
    YFinanceAdapter,
)
from personal_finance.data_sources.services import (
    DataSourceService,
    PriceData,
    YahooFinanceSource,
)


def _frame(rows, start=datetime(2026, 12, 4, 17, 0)):
    """Build an OHLCV DataFrame like yfinance's Ticker.history()."""
    index = pd.DatetimeIndex(
        [start + pd.Timedelta(days=i) for i in range(len(rows))]
    )
    return pd.DataFrame(
        rows,
        columns=["Open", "High", "Low", "Close", "Volume"],
        index=index,
    )


class TestSingleExceptionHierarchy:
    def test_services_reexports_adapter_errors(self):
        """One DataSourceError class, so callers can catch it from either module."""
        assert (
            services_module.DataSourceError is adapter_module.DataSourceError
        )
        assert services_module.RateLimitError is adapter_module.RateLimitError
        assert issubclass(
            services_module.APIError, adapter_module.DataSourceError
        )


class TestYFinanceCurrency:
    def setup_method(self):
        self.adapter = YFinanceAdapter()

    @patch("yfinance.Ticker")
    def test_b3_suffix_is_brl(self, mock_ticker_class):
        mock_ticker_class.return_value.history.return_value = _frame(
            [[37.0, 38.1, 36.9, 37.85, 1200]]
        )
        point = self.adapter.get_current_price("petr4.sa")
        assert point.symbol == "PETR4.SA"
        assert point.currency == "BRL"
        assert point.price == Decimal("37.85")

    @patch("yfinance.Ticker")
    def test_us_ticker_stays_usd(self, mock_ticker_class):
        mock_ticker_class.return_value.history.return_value = _frame(
            [[1, 2, 1, 2, 10]]
        )
        assert self.adapter.get_current_price("AAPL").currency == "USD"

    def test_accepts_long_b3_tickers(self):
        # Units/BDRs with suffix exceed the old 10-char cap.
        assert self.adapter._validate_symbol("TAEE11.SA") == "TAEE11.SA"
        assert self.adapter._validate_symbol("BPAC11.SA") == "BPAC11.SA"
        assert self.adapter._validate_symbol("AAPL34.SA") == "AAPL34.SA"
        with pytest.raises(InvalidSymbolError):
            self.adapter._validate_symbol("TOOLONGSYMBOL")


class TestYFinanceHistoricalRange:
    @patch("yfinance.Ticker")
    def test_fetch_historical_range_passes_dates(self, mock_ticker_class):
        ticker = mock_ticker_class.return_value
        ticker.history.return_value = _frame(
            [[10, 11, 9, 10.5, 100], [10.5, 12, 10, 11.5, 200]],
            start=datetime(2026, 1, 2),
        )
        series = YFinanceAdapter().fetch_historical_range(
            "VALE3.SA", date(2026, 1, 2), date(2026, 1, 3)
        )
        _, kwargs = ticker.history.call_args
        assert kwargs["start"] == date(2026, 1, 2)
        # yfinance's end bound is exclusive; the adapter makes it inclusive.
        assert kwargs["end"] == date(2026, 1, 4)
        assert [p.close_price for p in series.data_points] == [
            Decimal("10.5"),
            Decimal("11.5"),
        ]


class TestServiceInputAndCache:
    def setup_method(self):
        self.service = DataSourceService(MockAdapter())

    def test_whitespace_symbol_returns_none(self):
        assert self.service.get_current_price("   ") is None
        assert self.service.get_current_price(None) is None

    def test_whitespace_symbol_historical_raises(self):
        with pytest.raises(adapter_module.DataSourceError, match="empty"):
            self.service.fetch_historical("  ")

    @patch("personal_finance.data_sources.services.cache")
    def test_corrupt_cache_entry_is_treated_as_miss(self, mock_cache):
        mock_cache.get.return_value = "not-a-price-point"
        point = self.service.get_current_price("AAPL")
        assert point.symbol == "AAPL"
        mock_cache.set.assert_called_once()


class TestLegacyYahooSourceUsesRealData:
    """The legacy source used to return a fake 100.00 for every symbol."""

    @patch("personal_finance.data_sources.services.cache")
    @patch("yfinance.Ticker")
    def test_current_price_comes_from_yfinance(
        self, mock_ticker_class, mock_cache
    ):
        mock_cache.get.return_value = None
        mock_ticker_class.return_value.history.return_value = _frame(
            [[36.0, 37.0, 35.5, 36.4, 900], [36.4, 38.2, 36.1, 37.85, 1500]]
        )
        data = YahooFinanceSource().get_current_price("PETR4.SA")
        assert isinstance(data, PriceData)
        assert data.current_price == Decimal("37.85")
        assert data.previous_close == Decimal("36.4")
        assert data.day_high == Decimal("38.2")
        assert data.day_low == Decimal("36.1")
        assert data.volume == 1500
        assert data.currency == "BRL"

    @patch("personal_finance.data_sources.services.cache")
    @patch("yfinance.Ticker")
    def test_no_data_returns_none_not_placeholder(
        self, mock_ticker_class, mock_cache
    ):
        mock_cache.get.return_value = None
        mock_ticker_class.return_value.history.return_value = pd.DataFrame()
        assert YahooFinanceSource().get_current_price("ZZZZ3.SA") is None

    @patch("yfinance.Ticker")
    def test_historical_data_is_real(self, mock_ticker_class):
        mock_ticker_class.return_value.history.return_value = _frame(
            [[10, 11, 9, 10.5, 100]], start=datetime(2026, 1, 2)
        )
        rows = YahooFinanceSource().get_historical_data(
            "VALE3.SA", date(2026, 1, 2), date(2026, 1, 2)
        )
        assert len(rows) == 1
        assert rows[0].close_price == Decimal("10.5")
        assert rows[0].date == date(2026, 1, 2)

    @patch("yfinance.Ticker")
    def test_company_info_is_real(self, mock_ticker_class):
        mock_ticker_class.return_value.info = {
            "longName": "Petróleo Brasileiro S.A. - Petrobras",
            "currency": "BRL",
            "exchange": "SAO",
            "sector": "Energy",
        }
        info = YahooFinanceSource().get_company_info("PETR4.SA")
        assert info["name"].startswith("Petróleo")
        assert info["currency"] == "BRL"
