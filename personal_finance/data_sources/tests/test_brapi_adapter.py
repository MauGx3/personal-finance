"""BrapiAdapter: B3 stocks and FIIs through brapi.dev (offline tests)."""

import logging
import uuid
from datetime import date
from decimal import Decimal

import pytest
import requests

from personal_finance.data_sources.adapter import (
    DataSourceError,
    InvalidSymbolError,
    RateLimitError,
)
from personal_finance.data_sources.brapi_adapter import (
    BrapiAdapter,
    BrapiAuthError,
    BrapiClient,
    is_b3_ticker,
)
from personal_finance.data_sources.types import (
    CompanyInfo,
    HistoricalSeries,
    PricePoint,
)

from .brapi_fakes import FakeResponse, FakeSession, load_json

# Generated per run: a fake credential, so no token-like literal lives in
# the source for secret scanners to flag.
FAKE_TOKEN = uuid.uuid4().hex


def make_adapter(responses=None, route=None, token=None, batch=1):
    token = FAKE_TOKEN if token is None else token
    session = FakeSession(responses=responses, route=route)
    client = BrapiClient(
        token=token, base_url="https://brapi.dev", timeout=5, session=session
    )
    return BrapiAdapter(client=client, max_symbols_per_request=batch), session


class TestTickerRecognition:
    @pytest.mark.parametrize(
        "symbol",
        [
            "PETR4",
            "VALE3",
            "ITUB4",
            "MXRF11",
            "HGLG11",
            "TAEE11",
            "AAPL34",
            "petr4",
            "PETR4.SA",
        ],
    )
    def test_b3_tickers(self, symbol):
        assert is_b3_ticker(symbol)

    @pytest.mark.parametrize(
        "symbol",
        ["AAPL", "BRK.B", "tesouro-selic-01032031", "PETR", "PETR123", ""],
    )
    def test_not_b3(self, symbol):
        assert not is_b3_ticker(symbol)

    def test_validate_strips_sa_suffix(self):
        adapter, _ = make_adapter()
        assert adapter._validate_symbol(" petr4.sa ") == "PETR4"

    def test_validate_rejects_non_b3(self):
        adapter, _ = make_adapter()
        with pytest.raises(InvalidSymbolError):
            adapter._validate_symbol("AAPL")

    def test_supports_symbol(self):
        adapter, _ = make_adapter()
        assert adapter.supports_symbol("MXRF11")
        assert not adapter.supports_symbol("MSFT")


class TestCurrentPrice:
    def test_single_quote(self):
        adapter, session = make_adapter(
            [FakeResponse(payload=load_json("quote_petr4_vale3.json"))]
        )
        point = adapter.get_current_price("PETR4")
        assert isinstance(point, PricePoint)
        assert point.symbol == "PETR4"
        assert point.price == Decimal("37.85")
        assert point.currency == "BRL"
        assert point.volume == 41234500
        assert (
            point.timestamp.year == 2026 and point.timestamp.tzinfo is not None
        )
        call = session.calls[0]
        assert call["url"] == "https://brapi.dev/api/v2/stocks/quote"
        assert call["params"] == {"symbols": "PETR4"}
        assert call["headers"]["Authorization"] == f"Bearer {FAKE_TOKEN}"

    def test_quote_details_for_storage(self):
        adapter, _ = make_adapter(
            [FakeResponse(payload=load_json("quote_petr4_vale3.json"))]
        )
        quote = adapter.get_quote_details(["PETR4"])["PETR4"]
        assert quote.previous_close == Decimal("37.4")
        assert quote.day_high == Decimal("38.2")
        assert quote.day_low == Decimal("37.1")
        assert quote.market_cap == Decimal(492000000000)

    def test_unknown_ticker_404_returns_none(self):
        adapter, _ = make_adapter(
            [
                FakeResponse(
                    404, payload={"error": True, "message": "not found"}
                )
            ]
        )
        assert adapter.get_current_price("ZZZZ3") is None

    def test_renamed_ticker_keyed_by_requested_symbol(self, caplog):
        adapter, _ = make_adapter(
            [FakeResponse(payload=load_json("quote_renamed.json"))]
        )
        with caplog.at_level(logging.INFO):
            point = adapter.get_current_price("VVAR3")
        assert point.symbol == "VVAR3"
        assert point.price == Decimal("5.12")
        quote = adapter.last_renames
        assert quote == {"VVAR3": "BHIA3"}

    def test_no_token_sends_no_auth_header(self):
        adapter, session = make_adapter(
            [FakeResponse(payload=load_json("quote_petr4_vale3.json"))],
            token="",
        )
        adapter.get_current_price("PETR4")
        assert "Authorization" not in session.calls[0]["headers"]


class TestBulk:
    def test_free_plan_fans_out_one_request_per_ticker(self):
        payload = load_json("quote_petr4_vale3.json")
        petr4 = {**payload, "results": [payload["results"][0]]}
        vale3 = {**payload, "results": [payload["results"][1]]}
        adapter, session = make_adapter(
            [FakeResponse(payload=petr4), FakeResponse(payload=vale3)], batch=1
        )
        results = adapter.bulk_get_current(["PETR4", "VALE3", "PETR4"])
        assert [c["params"]["symbols"] for c in session.calls] == [
            "PETR4",
            "VALE3",
        ]
        assert results["PETR4"].price == Decimal("37.85")
        assert results["VALE3"].price == Decimal("61.02")

    def test_paid_plan_batches(self):
        adapter, session = make_adapter(
            [FakeResponse(payload=load_json("quote_petr4_vale3.json"))],
            batch=10,
        )
        results = adapter.bulk_get_current(["PETR4", "VALE3"])
        assert len(session.calls) == 1
        assert session.calls[0]["params"]["symbols"] == "PETR4,VALE3"
        assert set(results) == {"PETR4", "VALE3"}

    def test_invalid_symbols_map_to_none_without_request(self):
        adapter, session = make_adapter([])
        assert adapter.bulk_get_current(["AAPL"]) == {"AAPL": None}
        assert session.calls == []

    def test_missing_from_results_is_none(self):
        payload = load_json("quote_petr4_vale3.json")
        only_petr = {**payload, "results": [payload["results"][0]]}
        adapter, _ = make_adapter([FakeResponse(payload=only_petr)], batch=10)
        results = adapter.bulk_get_current(["PETR4", "ZZZZ3"])
        assert results["ZZZZ3"] is None


class TestErrors:
    def test_429_raises_rate_limit(self):
        adapter, _ = make_adapter(
            [FakeResponse(429, payload={"message": "limit"})]
        )
        with pytest.raises(RateLimitError):
            adapter.get_current_price("PETR4")

    @pytest.mark.parametrize("status", [401, 403])
    def test_auth_errors_are_explicit(self, status):
        adapter, _ = make_adapter(
            [FakeResponse(status, payload={"message": "no"})]
        )
        with pytest.raises(BrapiAuthError, match="BRAPI_API_KEY"):
            adapter.get_current_price("PETR4")

    def test_server_error(self):
        adapter, _ = make_adapter(
            [FakeResponse(500, payload={"message": "boom"})]
        )
        with pytest.raises(DataSourceError):
            adapter.get_current_price("PETR4")

    def test_network_error(self):
        adapter, _ = make_adapter(route=requests.ConnectionError("down"))
        with pytest.raises(DataSourceError):
            adapter.get_current_price("PETR4")

    def test_malformed_json(self):
        adapter, _ = make_adapter(
            [FakeResponse(200, payload=None, text="<html>")]
        )
        with pytest.raises(DataSourceError, match="invalid JSON"):
            adapter.get_current_price("PETR4")

    def test_unexpected_shape(self):
        adapter, _ = make_adapter(
            [FakeResponse(payload={"results": [{"oops": 1}]})]
        )
        assert adapter.get_current_price("PETR4") is None

    def test_token_never_logged(self, caplog):
        adapter, _ = make_adapter(
            [FakeResponse(500, payload={"message": "x"})]
        )
        with (
            caplog.at_level(logging.DEBUG),
            pytest.raises(DataSourceError) as exc,
        ):
            adapter.get_current_price("PETR4")
        assert FAKE_TOKEN not in caplog.text
        assert FAKE_TOKEN not in str(exc.value)


class TestHistorical:
    def test_parses_and_sorts_ascending(self):
        adapter, session = make_adapter(
            [FakeResponse(payload=load_json("historical_mxrf11.json"))]
        )
        series = adapter.fetch_historical("MXRF11", period="5d", interval="1d")
        assert isinstance(series, HistoricalSeries)
        assert session.calls[0]["url"].endswith("/api/v2/stocks/historical")
        assert session.calls[0]["params"]["range"] == "5d"
        assert session.calls[0]["params"]["interval"] == "1d"
        # The bar with a null close is skipped.
        # brapi stamps bars at midnight Sao Paulo time (03:00 UTC).
        assert [p.date for p in series.data_points] == [
            date(2026, 12, 3),
            date(2026, 12, 4),
        ]
        assert series.data_points[-1].close_price == Decimal("9.73")

    def test_unsupported_period(self):
        adapter, _ = make_adapter([])
        with pytest.raises(DataSourceError, match="period"):
            adapter.fetch_historical("MXRF11", period="7y")

    def test_unknown_ticker_history_is_empty(self):
        adapter, _ = make_adapter(
            [FakeResponse(404, payload={"message": "nf"})]
        )
        series = adapter.fetch_historical("ZZZZ3")
        assert series.data_points == []


class TestCompanyInfo:
    def test_from_quote(self):
        adapter, _ = make_adapter(
            [FakeResponse(payload=load_json("quote_petr4_vale3.json"))]
        )
        info = adapter.get_company_info("PETR4")
        assert isinstance(info, CompanyInfo)
        assert info.name == "Petróleo Brasileiro S.A. - Petrobras"
        assert info.currency == "BRL"
        assert info.exchange == "B3"
        assert info.market_cap == Decimal(492000000000)
