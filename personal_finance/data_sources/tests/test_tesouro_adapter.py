"""TesouroAdapter: Tesouro Direto via brapi, with the official CSV as fallback."""

from datetime import date
from decimal import Decimal

import pytest

from personal_finance.data_sources.adapter import (
    DataSourceError,
    InvalidSymbolError,
    RateLimitError,
)
from personal_finance.data_sources.brapi_adapter import BrapiClient
from personal_finance.data_sources.tesouro_adapter import (
    TesouroAdapter,
    TesouroTransparenteClient,
    bond_family,
    is_tesouro_slug,
    parse_tesouro_csv,
    parse_tesouro_slug,
)

from .brapi_fakes import FakeResponse, FakeSession, load_json, load_text

SELIC = "tesouro-selic-01032031"
IPCA = "tesouro-ipca-15052035"


def make_adapter(
    brapi_responses=None, brapi_route=None, csv_text=None, csv_error=None
):
    brapi_session = FakeSession(responses=brapi_responses, route=brapi_route)
    client = BrapiClient(
        token="t", base_url="https://brapi.dev", session=brapi_session
    )

    def csv_route(url, params):
        if csv_error:
            raise csv_error
        return FakeResponse(200, text=csv_text or "")

    csv_session = FakeSession(route=csv_route)
    csv_client = TesouroTransparenteClient(
        url="https://www.tesourotransparente.gov.br/x.csv", session=csv_session
    )
    adapter = TesouroAdapter(client=client, csv_client=csv_client)
    return adapter, brapi_session, csv_session


class TestSlugs:
    def test_recognises_slugs(self):
        assert is_tesouro_slug(SELIC)
        assert is_tesouro_slug("TESOURO-IPCA-COM-JUROS-SEMESTRAIS-15052035")
        assert not is_tesouro_slug("PETR4")
        assert not is_tesouro_slug("tesouro-selic")
        assert not is_tesouro_slug("tesouro-selic-32132031")  # impossible date

    def test_parse_slug(self):
        family, maturity = parse_tesouro_slug(
            "tesouro-ipca-com-juros-semestrais-15052035"
        )
        assert maturity == date(2035, 5, 15)
        assert family == frozenset({"ipca", "juros", "semestrais"})

    @pytest.mark.parametrize(
        "csv_name, slug",
        [
            ("Tesouro Selic", "tesouro-selic-01032031"),
            ("Tesouro IPCA+", "tesouro-ipca-15052035"),
            (
                "Tesouro IPCA+ com Juros Semestrais",
                "tesouro-ipca-juros-semestrais-15052035",
            ),
            (
                "Tesouro Renda+ Aposentadoria Extra",
                "tesouro-renda-aposentadoria-extra-15122049",
            ),
            ("Tesouro Educa+", "tesouro-educa-15122030"),
            (
                "Tesouro Prefixado com Juros Semestrais",
                "tesouro-prefixado-com-juros-semestrais-01012035",
            ),
        ],
    )
    def test_csv_names_match_slug_families(self, csv_name, slug):
        assert bond_family(csv_name) == parse_tesouro_slug(slug)[0]

    def test_validate_lowercases(self):
        adapter, _, _ = make_adapter()
        assert adapter._validate_symbol(" TESOURO-SELIC-01032031 ") == SELIC
        with pytest.raises(InvalidSymbolError):
            adapter._validate_symbol("PETR4")

    def test_supports_symbol(self):
        adapter, _, _ = make_adapter()
        assert adapter.supports_symbol(SELIC)
        assert not adapter.supports_symbol("MXRF11")


class TestCurrentPrice:
    def test_values_at_sell_price(self):
        adapter, session, _ = make_adapter(
            [FakeResponse(payload=load_json("treasury_indicators.json"))]
        )
        point = adapter.get_current_price(SELIC)
        assert point.price == Decimal("18925.53")  # sellPrice, never buyPrice
        assert point.currency == "BRL"
        assert point.symbol == SELIC
        assert point.timestamp.date() == date(2026, 12, 4)
        assert session.calls[0]["url"].endswith("/api/v2/treasury/indicators")
        assert session.calls[0]["params"] == {"symbols": SELIC}

    def test_bond_not_on_sale_still_priced(self):
        adapter, _, _ = make_adapter(
            [FakeResponse(payload=load_json("treasury_indicators.json"))]
        )
        quote = adapter.get_bond_quotes([IPCA])[IPCA]
        assert quote.buy_price is None and quote.buy_rate is None
        assert quote.valuation_price == Decimal("2290.11")
        assert quote.sell_rate == Decimal("7.58")
        assert quote.rate_type == "realAnnualRateOverIpca"
        assert quote.indexer == "IPCA"
        assert quote.maturity_date == date(2035, 5, 15)
        assert quote.source == "brapi"

    def test_rates_kept_separate_from_prices(self):
        adapter, _, _ = make_adapter(
            [FakeResponse(payload=load_json("treasury_indicators.json"))]
        )
        quote = adapter.get_bond_quotes([SELIC])[SELIC]
        assert quote.buy_rate == Decimal("0.08")
        assert quote.sell_rate == Decimal("0.09")
        assert quote.buy_price == Decimal("18944.78")
        assert quote.sell_price == Decimal("18925.53")
        assert quote.rate_type == "spreadOverSelic"

    def test_base_price_used_when_sell_price_missing(self):
        payload = load_json("treasury_indicators.json")
        payload["results"][0]["sellPrice"] = None
        payload["results"][0]["basePrice"] = 18900.0
        adapter, _, _ = make_adapter([FakeResponse(payload=payload)])
        assert adapter.get_current_price(SELIC).price == Decimal("18900.0")

    def test_batches_of_twenty(self):
        slugs = [f"tesouro-selic-0103{2030 + i}" for i in range(25)]
        empty = {"results": []}
        adapter, session, _ = make_adapter(
            [FakeResponse(payload=empty), FakeResponse(payload=empty)]
        )
        adapter.get_bond_quotes(slugs)
        assert [
            len(c["params"]["symbols"].split(",")) for c in session.calls
        ] == [
            20,
            5,
        ]


class TestCsvFallback:
    def test_parse_csv(self):
        rows = list(
            parse_tesouro_csv(load_text("tesouro_transparente_sample.csv"))
        )
        assert len(rows) == 6
        selic = rows[1]
        assert selic.bond_type == "Tesouro Selic"
        assert selic.maturity_date == date(2031, 3, 1)
        assert selic.base_date == date(2026, 12, 4)
        assert selic.sell_price == Decimal("18925.53")
        ipca = rows[3]
        assert ipca.buy_price is None and ipca.buy_rate is None

    def test_parse_csv_skips_bad_rows(self):
        text = (
            "Tipo Titulo;Data Vencimento;Data Base;Taxa Compra Manha;Taxa Venda Manha;"
            "PU Compra Manha;PU Venda Manha;PU Base Manha\n"
            "Tesouro Selic;not-a-date;04/12/2026;0,1;0,1;1;1;1\n"
            ";01/03/2031;04/12/2026;0,1;0,1;1;1;1\n"
            "Tesouro Selic;01/03/2031;04/12/2026;0,1;0,1;1,5;1,4;1,4\n"
        )
        rows = list(parse_tesouro_csv(text))
        assert len(rows) == 1 and rows[0].sell_price == Decimal("1.4")

    def test_parse_csv_with_bom_and_latin1_header(self):
        text = "﻿" + load_text("tesouro_transparente_sample.csv")
        assert len(list(parse_tesouro_csv(text))) == 6

    def test_fallback_when_brapi_down(self):
        adapter, _, csv_session = make_adapter(
            brapi_responses=[FakeResponse(503, payload={"message": "down"})],
            csv_text=load_text("tesouro_transparente_sample.csv"),
        )
        quote = adapter.get_bond_quotes([SELIC])[SELIC]
        assert quote.source == "tesouro_transparente"
        assert quote.valuation_price == Decimal("18925.53")
        assert quote.base_date == date(2026, 12, 4)  # latest row wins
        assert len(csv_session.calls) == 1

    def test_fallback_on_rate_limit(self):
        adapter, _, _ = make_adapter(
            brapi_responses=[FakeResponse(429, payload={"message": "quota"})],
            csv_text=load_text("tesouro_transparente_sample.csv"),
        )
        assert adapter.get_current_price(IPCA).price == Decimal("2290.11")

    def test_fallback_fills_only_missing_bonds(self):
        payload = load_json("treasury_indicators.json")
        payload["results"] = [payload["results"][0]]  # brapi misses IPCA
        adapter, _, _csv_session = make_adapter(
            brapi_responses=[FakeResponse(payload=payload)],
            csv_text=load_text("tesouro_transparente_sample.csv"),
        )
        quotes = adapter.get_bond_quotes([SELIC, IPCA])
        assert quotes[SELIC].source == "brapi"
        assert quotes[IPCA].source == "tesouro_transparente"

    def test_both_sources_down_raises(self):
        adapter, _, _ = make_adapter(
            brapi_responses=[FakeResponse(500, payload={"message": "x"})],
            csv_error=ConnectionError("csv down"),
        )
        with pytest.raises(DataSourceError):
            adapter.get_current_price(SELIC)

    def test_rate_limit_reraised_when_fallback_also_fails(self):
        adapter, _, _ = make_adapter(
            brapi_responses=[FakeResponse(429, payload={"message": "x"})],
            csv_error=ConnectionError("csv down"),
        )
        with pytest.raises(RateLimitError):
            adapter.get_current_price(SELIC)

    def test_unknown_bond_is_none(self):
        adapter, _, _ = make_adapter(
            brapi_responses=[FakeResponse(payload={"results": []})],
            csv_text=load_text("tesouro_transparente_sample.csv"),
        )
        assert adapter.get_current_price("tesouro-selic-01032099") is None


class TestHistorical:
    def test_history_from_brapi(self):
        adapter, session, _ = make_adapter(
            [FakeResponse(payload=load_json("treasury_history.json"))]
        )
        series = adapter.fetch_historical(SELIC, period="1mo")
        call = session.calls[0]
        assert call["url"].endswith("/api/v2/treasury/indicators/history")
        assert call["params"]["symbols"] == SELIC
        assert "startDate" in call["params"]
        assert [p.date for p in series.data_points] == [
            date(2026, 12, 3),
            date(2026, 12, 4),
        ]
        assert series.data_points[-1].close_price == Decimal("18925.53")

    def test_history_falls_back_to_csv(self):
        adapter, _, _ = make_adapter(
            brapi_responses=[FakeResponse(500, payload={"message": "x"})],
            csv_text=load_text("tesouro_transparente_sample.csv"),
        )
        series = adapter.fetch_historical(SELIC, period="max")
        assert [p.close_price for p in series.data_points] == [
            Decimal("18918.00"),
            Decimal("18925.53"),
        ]

    def test_rejects_intraday_interval(self):
        adapter, _, _ = make_adapter()
        with pytest.raises(DataSourceError, match="daily"):
            adapter.fetch_historical(SELIC, interval="1h")


class TestCompanyInfo:
    def test_bond_info(self):
        adapter, _, _ = make_adapter(
            [FakeResponse(payload=load_json("treasury_indicators.json"))]
        )
        info = adapter.get_company_info(SELIC)
        assert info.name == "Tesouro Selic 2031"
        assert info.currency == "BRL"
        assert info.exchange == "TESOURO_DIRETO"


class TestListBonds:
    def test_list_bonds_pages(self):
        page1 = {
            "results": load_json("treasury_indicators.json")["results"][:1],
            "pagination": {
                "page": 1,
                "limit": 1,
                "totalItems": 2,
                "totalPages": 2,
                "hasNextPage": True,
            },
        }
        page2 = {
            "results": load_json("treasury_indicators.json")["results"][1:],
            "pagination": {
                "page": 2,
                "limit": 1,
                "totalItems": 2,
                "totalPages": 2,
                "hasNextPage": False,
            },
        }
        adapter, session, _ = make_adapter(
            [FakeResponse(payload=page1), FakeResponse(payload=page2)]
        )
        bonds = adapter.list_bonds()
        assert [b.slug for b in bonds] == [SELIC, IPCA]
        assert session.calls[0]["url"].endswith("/api/v2/treasury/list")
        assert session.calls[1]["params"]["page"] == 2
