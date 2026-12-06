"""Symbol routing: B3 tickers -> brapi then Yahoo (.SA); Tesouro codes -> Tesouro."""

from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from django.core.cache import cache

from personal_finance.data_sources.adapter import (
    BaseDataSourceAdapter,
    DataSourceError,
    RateLimitError,
)
from personal_finance.data_sources.brapi_adapter import BrapiQuote
from personal_finance.data_sources.services import (
    AlphaVantageSource,
    BrapiSource,
    DataSourceManager,
    PriceData,
    RoutedDataSourceService,
    StockdexSource,
    TesouroSource,
    YahooB3Adapter,
    route_for,
)
from personal_finance.data_sources.tesouro_adapter import TesouroBondQuote
from personal_finance.data_sources.types import PricePoint

SELIC = "tesouro-selic-01032031"


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


class StubAdapter(BaseDataSourceAdapter):
    """Adapter whose answers (or errors) are scripted per test."""

    max_symbol_length = 64

    def __init__(self, name, prices=None, error=None, currency="BRL"):
        super().__init__(name)
        self.prices = prices or {}
        self.error = error
        self.currency = currency
        self.calls = []

    def _answer(self, symbol):
        self.calls.append(symbol)
        if self.error:
            raise self.error
        price = self.prices.get(symbol)
        if price is None:
            return None
        return PricePoint(
            symbol=symbol,
            price=Decimal(price),
            timestamp=datetime(2026, 12, 4, tzinfo=UTC),
            currency=self.currency,
        )

    def get_current_price(self, symbol):
        return self._answer(symbol)

    def bulk_get_current(self, symbols):
        return {s: self._answer(s) for s in symbols}

    def fetch_historical(self, symbol, period="1y", interval="1d"):
        raise NotImplementedError

    def get_company_info(self, symbol):
        return None


class TestRouteTable:
    @pytest.mark.parametrize(
        "symbol, route",
        [
            ("PETR4", "b3"),
            ("mxrf11", "b3"),
            ("PETR4.SA", "b3"),
            (SELIC, "tesouro"),
            ("TESOURO-SELIC-01032031", "tesouro"),
            ("AAPL", "default"),
            ("BRK.B", "default"),
        ],
    )
    def test_route_for(self, symbol, route):
        assert route_for(symbol) == route


def make_service(brapi=None, yahoo_b3=None, tesouro=None, default=None):
    return RoutedDataSourceService(
        routes={
            "b3": [
                brapi or StubAdapter("brapi"),
                yahoo_b3 or StubAdapter("yahoo_b3"),
            ],
            "tesouro": [tesouro or StubAdapter("tesouro")],
            "default": [default or StubAdapter("yahoo", currency="USD")],
        },
        cache_seconds={"b3": 900, "tesouro": 21600, "default": 300},
    )


class TestRoutedService:
    def test_b3_goes_to_brapi_first(self):
        brapi = StubAdapter("brapi", {"PETR4": "37.85"})
        yahoo = StubAdapter("yahoo_b3", {"PETR4": "37.80"})
        service = make_service(brapi=brapi, yahoo_b3=yahoo)
        point = service.get_current_price(" petr4 ")
        assert point.price == Decimal("37.85")
        assert yahoo.calls == []

    def test_b3_falls_back_to_yahoo_on_error(self):
        brapi = StubAdapter("brapi", error=DataSourceError("down"))
        yahoo = StubAdapter("yahoo_b3", {"PETR4": "37.80"})
        point = make_service(brapi=brapi, yahoo_b3=yahoo).get_current_price(
            "PETR4"
        )
        assert point.price == Decimal("37.80")

    def test_b3_falls_back_when_brapi_has_no_quote(self):
        brapi = StubAdapter("brapi", {})
        yahoo = StubAdapter("yahoo_b3", {"PETR4": "37.80"})
        point = make_service(brapi=brapi, yahoo_b3=yahoo).get_current_price(
            "PETR4"
        )
        assert point.price == Decimal("37.80")

    def test_rate_limited_adapter_is_skipped_for_a_while(self):
        brapi = StubAdapter("brapi", error=RateLimitError("429"))
        yahoo = StubAdapter("yahoo_b3", {"PETR4": "1", "VALE3": "2"})
        service = make_service(brapi=brapi, yahoo_b3=yahoo)
        service.get_current_price("PETR4")
        service.get_current_price("VALE3")
        assert brapi.calls == ["PETR4"]  # not asked again during cooldown

    def test_tesouro_route(self):
        tesouro = StubAdapter("tesouro", {SELIC: "18925.53"})
        default = StubAdapter("yahoo")
        service = make_service(tesouro=tesouro, default=default)
        point = service.get_current_price("TESOURO-SELIC-01032031")
        assert point.price == Decimal("18925.53")
        assert tesouro.calls == [SELIC]
        assert default.calls == []

    def test_us_symbols_keep_default_route(self):
        brapi = StubAdapter("brapi")
        default = StubAdapter("yahoo", {"AAPL": "190"}, currency="USD")
        point = make_service(brapi=brapi, default=default).get_current_price(
            "AAPL"
        )
        assert point.currency == "USD"
        assert brapi.calls == []

    def test_cache_hit_makes_no_second_request(self):
        brapi = StubAdapter("brapi", {"PETR4": "37.85"})
        service = make_service(brapi=brapi)
        service.get_current_price("PETR4")
        service.get_current_price("PETR4")
        assert brapi.calls == ["PETR4"]

    def test_last_known_price_when_everything_fails(self):
        brapi = StubAdapter("brapi", {"PETR4": "37.85"})
        service = make_service(brapi=brapi)
        service.get_current_price("PETR4")
        cache.delete(service._cache_key("b3", "PETR4"))  # quote cache expired
        brapi.error = DataSourceError("down")
        service.routes["b3"][1].error = DataSourceError("down")
        point = service.get_current_price("PETR4")
        assert point.price == Decimal("37.85")

    def test_raises_when_no_source_and_no_last_price(self):
        service = make_service(
            brapi=StubAdapter("brapi", error=DataSourceError("x")),
            yahoo_b3=StubAdapter("yahoo_b3", error=DataSourceError("y")),
        )
        with pytest.raises(DataSourceError):
            service.get_current_price("PETR4")

    def test_unknown_everywhere_returns_none(self):
        assert make_service().get_current_price("ZZZZ3") is None

    def test_bulk_groups_by_route_and_fills_gaps(self):
        brapi = StubAdapter("brapi", {"PETR4": "37.85"})
        yahoo = StubAdapter("yahoo_b3", {"VALE3": "61"})
        tesouro = StubAdapter("tesouro", {SELIC: "18925.53"})
        default = StubAdapter("yahoo", {"AAPL": "190"}, currency="USD")
        service = make_service(
            brapi=brapi, yahoo_b3=yahoo, tesouro=tesouro, default=default
        )
        results = service.bulk_get_current(["PETR4", "VALE3", SELIC, "AAPL"])
        assert {k: str(v.price) for k, v in results.items()} == {
            "PETR4": "37.85",
            "VALE3": "61",
            SELIC: "18925.53",
            "AAPL": "190",
        }
        assert yahoo.calls == ["VALE3"]  # only the gap went to the fallback

    def test_route_override(self):
        brapi = StubAdapter("brapi", {"ABCD3": "1"})
        default = StubAdapter("yahoo", {"ABCD3": "2"}, currency="USD")
        service = make_service(brapi=brapi, default=default)
        assert service.get_current_price(
            "ABCD3", route="default"
        ).price == Decimal(2)


class TestYahooB3Adapter:
    def test_adds_and_strips_suffix(self):
        inner = MagicMock()
        inner.get_current_price.return_value = PricePoint(
            symbol="PETR4.SA",
            price=Decimal("37.8"),
            timestamp=datetime(2026, 12, 4),
            currency="BRL",
        )
        adapter = YahooB3Adapter(inner=inner)
        point = adapter.get_current_price("PETR4")
        inner.get_current_price.assert_called_once_with("PETR4.SA")
        assert point.symbol == "PETR4"


class TestLegacyManagerRouting:
    def _quote(self):
        return BrapiQuote(
            requested_symbol="PETR4",
            symbol="PETR4",
            price=Decimal("37.85"),
            timestamp=datetime(2026, 12, 4, 20, 7, tzinfo=UTC),
            previous_close=Decimal("37.4"),
            day_high=Decimal("38.2"),
            day_low=Decimal("37.1"),
            volume=100,
            market_cap=Decimal(1),
        )

    def test_placeholder_sources_not_in_default_chain(self):
        names = [s.name for s in DataSourceManager().sources]
        assert "Stockdx" not in names and "Alpha Vantage" not in names

    def test_placeholder_sources_never_invent_prices(self):
        assert StockdexSource().get_current_price("AAPL") is None
        assert AlphaVantageSource().get_current_price("AAPL") is None

    def test_b3_symbol_uses_brapi_source(self):
        brapi = MagicMock()
        brapi.get_quote_details.return_value = {"PETR4": self._quote()}
        manager = DataSourceManager(
            brapi_adapter=brapi, tesouro_adapter=MagicMock()
        )
        data = manager.get_current_price("PETR4")
        assert isinstance(data, PriceData)
        assert data.current_price == Decimal("37.85")
        assert data.previous_close == Decimal("37.4")
        assert data.currency == "BRL"
        assert data.source == "brapi"

    def test_b3_rate_limit_opens_breaker_and_falls_back(self):
        brapi = MagicMock()
        brapi.get_quote_details.side_effect = RateLimitError("429")
        manager = DataSourceManager(
            brapi_adapter=brapi, tesouro_adapter=MagicMock()
        )
        yahoo = manager.routes["b3"][1]
        yahoo.get_current_price = MagicMock(
            return_value=PriceData(
                symbol="PETR4", current_price=Decimal("37.8"), currency="BRL"
            )
        )
        assert manager.get_current_price("PETR4").current_price == Decimal(
            "37.8"
        )
        assert not manager.routes["b3"][0].is_available()

    def test_tesouro_symbol_uses_tesouro_source_with_metadata(self):
        quote = TesouroBondQuote(
            slug=SELIC,
            bond_type="Tesouro Selic",
            maturity_date=date(2031, 3, 1),
            base_date=date(2026, 12, 4),
            indexer="SELIC",
            sell_price=Decimal("18925.53"),
            buy_price=Decimal("18944.78"),
            sell_rate=Decimal("0.09"),
            rate_type="spreadOverSelic",
        )
        tesouro = MagicMock()
        tesouro.get_bond_quotes.return_value = {SELIC: quote}
        manager = DataSourceManager(
            brapi_adapter=MagicMock(), tesouro_adapter=tesouro
        )
        data = manager.get_current_price("TESOURO-SELIC-01032031")
        assert data.current_price == Decimal("18925.53")
        assert data.currency == "BRL"
        assert data.source == "brapi"
        assert data.metadata["tesouro"]["sell_rate"] == "0.09"
        assert data.last_updated.date() == date(2026, 12, 4)

    def test_sources_are_wrapped_correctly(self):
        assert isinstance(BrapiSource(adapter=MagicMock()).name, str)
        assert isinstance(TesouroSource(adapter=MagicMock()).name, str)
