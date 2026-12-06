"""Tests for the IRPF asset classification used by the Django adapter."""

from types import SimpleNamespace

import pytest

from personal_finance.tax.irpf_service import classify_asset, is_brazilian

pytestmark = [pytest.mark.tax]


def asset(symbol, asset_type="STOCK", currency="BRL", exchange="", **meta):
    return SimpleNamespace(
        pk=symbol,
        symbol=symbol,
        name=symbol,
        asset_type=asset_type,
        currency=currency,
        exchange=exchange,
        metadata=meta,
    )


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        (asset("PETR4"), "acao"),
        (asset("TAEE11"), "acao"),  # units trade as shares
        (asset("AAPL34"), "bdr"),
        (asset("BOVA11", "ETF"), "etf"),
        (asset("HGLG11", "FUND"), "fii"),
        (asset("TESOURO-IPCA-2035", "BOND"), "renda_fixa"),
        (asset("PETR4.SA", currency=""), "acao"),
        (asset("VALE3", currency="", exchange="B3"), "acao"),
        (asset("AAPL", currency="USD"), None),
        (asset("BTC", "CRYPTO"), None),
        (asset("KNCR11", "STOCK", irpf_class="fii"), "fii"),
    ],
)
def test_classify_asset(item, expected):
    assert classify_asset(item) == expected


def test_us_assets_are_not_brazilian():
    assert not is_brazilian(asset("MSFT", currency="USD", exchange="NASDAQ"))
