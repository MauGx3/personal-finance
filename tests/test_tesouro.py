"""Tesouro Direto: bond tickers, the Treasury price file, and provider routing."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone

from apps.assets.models import Asset, AssetClass, Exchange
from apps.data_sources.base import ProviderError, SymbolNotFound
from apps.data_sources.models import PriceQuote
from apps.data_sources.providers.tesouro import (
    TesouroDiretoProvider,
    parse_prices,
    parse_symbol,
)
from apps.data_sources.services import sync_all

HEADER = (
    "Tipo Titulo;Data Vencimento;Data Base;Taxa Compra Manha;Taxa Venda Manha;"
    "PU Compra Manha;PU Venda Manha;PU Base Manha\n"
)
ROWS = [
    "Tesouro IPCA+;15/05/2035;02/01/2024;5,80;5,92;2.100,10;2.080,55;2.080,00",
    "Tesouro IPCA+;15/05/2035;03/01/2024;5,81;5,93;2.101,10;2.081,55;2.081,00",
    "Tesouro Selic;01/03/2029;02/01/2024;0,10;0,11;14.200,00;14.190,30;14.190,00",
    # no sell-back price published: fall back to the base price
    "Tesouro Selic;01/03/2029;03/01/2024;0,10;0,11;0,00;0,00;14.195,00",
    # two bonds of one family maturing in the same year
    "Tesouro IPCA+ com Juros Semestrais;15/05/2045;02/01/2024;5,7;5,8;4.000,00;3.990,00;3.990,00",
    "Tesouro IPCA+ com Juros Semestrais;15/08/2045;02/01/2024;5,7;5,8;4.100,00;4.090,00;4.090,00",
    "Tesouro Renda+ Aposentadoria Extra;15/12/2065;02/01/2024;6,1;6,2;1.000,00;990,00;990,00",
    "Tesouro Selic;not a date;02/01/2024;0,1;0,1;1,00;1,00;1,00",
]
CSV = HEADER + "\n".join(ROWS) + "\n"
START, END = date(2024, 1, 1), date(2024, 1, 31)


def provider(text: str = CSV, encoding: str = "utf-8") -> TesouroDiretoProvider:
    calls = []

    def fetch(url: str) -> bytes:
        calls.append(url)
        return text.encode(encoding)

    instance = TesouroDiretoProvider(fetch=fetch)
    instance.calls = calls
    return instance


@pytest.mark.parametrize(
    ("symbol", "family", "year", "maturity"),
    [
        ("IPCA2035", "IPCA", 2035, None),
        ("ipcaj20450515", "IPCAJ", 2045, date(2045, 5, 15)),
        ("SELIC2029", "SELIC", 2029, None),
        ("RENDA2065", "RENDA", 2065, None),
    ],
)
def test_parse_symbol(symbol, family, year, maturity):
    bond = parse_symbol(symbol)
    assert (bond.family, bond.year, bond.maturity) == (family, year, maturity)


@pytest.mark.parametrize("symbol", ["PETR4", "IPCA35", "XYZ2035", "IPCA20351399", ""])
def test_parse_symbol_rejects_other_tickers(symbol):
    with pytest.raises(SymbolNotFound):
        parse_symbol(symbol)


def test_daily_closes_use_the_sell_back_price():
    closes = provider().daily_closes("IPCA2035", START, END)
    assert [(c.day, c.close) for c in closes] == [
        (date(2024, 1, 2), Decimal("2080.55")),
        (date(2024, 1, 3), Decimal("2081.55")),
    ]


def test_daily_closes_fall_back_to_the_base_price_and_respect_the_range():
    closes = provider().daily_closes("SELIC2029", date(2024, 1, 3), END)
    assert [(c.day, c.close) for c in closes] == [(date(2024, 1, 3), Decimal("14195.00"))]


def test_a_year_shared_by_two_bonds_needs_the_full_date():
    source = provider()
    with pytest.raises(SymbolNotFound, match="IPCAJ20450515"):
        source.daily_closes("IPCAJ2045", START, END)
    closes = source.daily_closes("IPCAJ20450815", START, END)
    assert [c.close for c in closes] == [Decimal("4090.00")]


def test_unknown_bond_and_one_download_per_run():
    source = provider()
    with pytest.raises(SymbolNotFound):
        source.daily_closes("PRE2031", START, END)
    source.daily_closes("RENDA2065", START, END)
    assert source.calls == ["https://tesouro.invalid/prices.csv"]


def test_latin1_file_with_accented_titles_is_read():
    text = CSV + "Tésouro Educa+;15/12/2030;02/01/2024;1;1;0;100,00;100,00\n"
    closes = provider(text, encoding="latin-1").daily_closes("EDUCA2030", START, END)
    assert closes[0].close == Decimal("100.00")


def test_file_without_expected_columns_is_an_error():
    with pytest.raises(ProviderError, match="expected columns"):
        provider("a;b;c\n1;2;3\n").daily_closes("IPCA2035", START, END)
    assert parse_prices(HEADER) == {}


def test_download_failure_is_a_provider_error():
    def fail(url: str) -> bytes:
        raise OSError("connection refused")

    with pytest.raises(ProviderError, match="Could not download"):
        TesouroDiretoProvider(fetch=fail).daily_closes("IPCA2035", START, END)


@override_settings(TESOURO_PRICES_URL="file:///etc/passwd")
def test_only_https_addresses_are_downloaded():
    with pytest.raises(ProviderError, match="https"):
        TesouroDiretoProvider().daily_closes("IPCA2035", START, END)


def test_info_names_the_bond():
    info = TesouroDiretoProvider().info("IPCA2035")
    assert (info.name, info.currency) == ("Tesouro IPCA+ 2035", "BRL")


@pytest.mark.django_db
def test_tesouro_assets_default_to_fixed_income_in_brl():
    asset, created = Asset.get_or_create_for_ticker("ipca2035", Exchange.TESOURO)
    assert created
    assert (asset.ticker, asset.asset_class, asset.currency) == (
        "IPCA2035",
        AssetClass.FIXED_INCOME,
        "BRL",
    )
    assert asset.quote_symbol == "IPCA2035"


class RecentTesouro(TesouroDiretoProvider):
    """A Tesouro provider whose file holds the last week, so incremental syncs find it."""

    def __init__(self) -> None:
        today = timezone.localdate()
        rows = [
            f"Tesouro IPCA+;15/05/2035;{today - timedelta(days=n):%d/%m/%Y};5,8;5,9;0;3.000,00;0"
            for n in range(7)
        ]
        text = HEADER + "\n".join(rows) + "\n"
        super().__init__(fetch=lambda url: text.encode())


ROUTED = {
    "PRICE_PROVIDERS": {
        "fake": "tests.fakes.FakeProvider",
        "tesouro": "tests.test_tesouro.RecentTesouro",
    },
    "PRICE_PROVIDER_BY_EXCHANGE": {"TESOURO": "tesouro"},
}


@pytest.fixture
def ipca2035(db):
    return Asset.get_or_create_for_ticker("IPCA2035", Exchange.TESOURO)[0]


@pytest.mark.django_db
@override_settings(**ROUTED)
def test_sync_all_routes_tesouro_bonds_to_their_provider(portfolio, petr4, ipca2035, trade):
    recent = (timezone.localdate() - timedelta(days=5)).isoformat()
    trade(petr4, "BUY", recent, 1, 1)
    trade(ipca2035, "BUY", recent, 1, 2900)

    report = sync_all()

    assert not report.errors
    assert set(report.quotes) == {"PETR4", "IPCA2035"}
    assert {q.source for q in PriceQuote.objects.filter(asset=ipca2035)} == {"tesouro"}
    assert {q.source for q in PriceQuote.objects.filter(asset=petr4)} == {"fake"}


@pytest.mark.django_db
@override_settings(**ROUTED)
def test_explicit_provider_is_used_for_every_asset(portfolio, ipca2035, trade):
    from tests.fakes import FakeProvider

    trade(ipca2035, "BUY", (timezone.localdate() - timedelta(days=5)).isoformat(), 1, 2900)
    report = sync_all(FakeProvider())
    assert "IPCA2035" in report.errors  # the fake knows no bonds
    assert not PriceQuote.objects.exists()


@pytest.mark.django_db
@override_settings(**ROUTED)
def test_sync_prices_command_routes_without_provider_option(portfolio, ipca2035, trade, capsys):
    trade(ipca2035, "BUY", (timezone.localdate() - timedelta(days=3)).isoformat(), 1, 2900)
    call_command("sync_prices")
    assert "IPCA2035" in capsys.readouterr().out
    assert PriceQuote.objects.filter(asset=ipca2035, source="tesouro").exists()


@pytest.mark.django_db
@override_settings(**ROUTED)
def test_watched_tesouro_bonds_are_routed_to_their_provider(user, aapl, ipca2035):
    from apps.tracking.models import WatchedAsset
    from apps.tracking.services import sync_watched_assets

    WatchedAsset.objects.create(user=user, asset=aapl)
    WatchedAsset.objects.create(user=user, asset=ipca2035)

    report = sync_watched_assets(start=timezone.localdate() - timedelta(days=7))

    assert not report.errors
    assert {q.source for q in PriceQuote.objects.filter(asset=ipca2035)} == {"tesouro"}
    assert {q.source for q in PriceQuote.objects.filter(asset=aapl)} == {"fake"}


@pytest.mark.django_db
@override_settings(**ROUTED)
def test_track_stocks_command_routes_without_provider_option(user, ipca2035):
    from io import StringIO

    from apps.tracking.models import WatchedAsset

    WatchedAsset.objects.create(user=user, asset=ipca2035)
    out = StringIO()
    call_command("track_stocks", "--days", "7", stdout=out)
    assert "IPCA2035:" in out.getvalue()
    assert PriceQuote.objects.filter(asset=ipca2035, source="tesouro").exists()
