"""Live checks against brapi.dev and Tesouro Transparente (opt-in).

Skipped unless BRAPI_LIVE_TESTS=1. They hit the real APIs so a breaking
upstream change shows up here instead of being hidden by the offline fixtures.
PETR4, MGLU3, VALE3 and ITUB4 answer without a token (as of 2026-12-06);
set BRAPI_API_KEY to test anything else.

    BRAPI_LIVE_TESTS=1 pytest personal_finance/data_sources/tests/test_brapi_live.py
"""

import os
from decimal import Decimal

import pytest

from personal_finance.data_sources.brapi_adapter import (
    BrapiAdapter,
    BrapiClient,
)
from personal_finance.data_sources.tesouro_adapter import TesouroAdapter

pytestmark = [
    pytest.mark.external_api,
    pytest.mark.skipif(
        os.environ.get("BRAPI_LIVE_TESTS") != "1",
        reason="set BRAPI_LIVE_TESTS=1 to call brapi.dev",
    ),
]


def _client():
    return BrapiClient(token=os.environ.get("BRAPI_API_KEY", ""))


def test_live_quote_sandbox_tickers():
    adapter = BrapiAdapter(client=_client())
    for ticker in ("PETR4", "VALE3"):
        point = adapter.get_current_price(ticker)
        assert point is not None, f"no quote for {ticker}"
        assert point.price > Decimal(0)
        assert point.currency == "BRL"


def test_live_history():
    series = BrapiAdapter(client=_client()).fetch_historical(
        "PETR4", "5d", "1d"
    )
    assert series.data_points
    dates = [p.date for p in series.data_points]
    assert dates == sorted(dates)


def test_live_tesouro_list_and_quote():
    adapter = TesouroAdapter(client=_client())
    bonds = adapter.list_bonds(max_pages=1)
    assert bonds, "treasury list is empty"
    quote = adapter.get_bond_quotes([bonds[0].slug])[bonds[0].slug]
    assert quote is not None and quote.valuation_price > Decimal(0)
