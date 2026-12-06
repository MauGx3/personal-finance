"""Portfolio valuation never adds amounts in different currencies."""

from datetime import date
from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from personal_finance.assets.models import Asset
from personal_finance.portfolios.models import Portfolio, Position
from personal_finance.portfolios.serializers import (
    PortfolioDetailSerializer,
    PortfolioListSerializer,
)


def _position(portfolio, symbol, currency, price, qty, cost, **asset_fields):
    asset = Asset.objects.create(
        symbol=symbol,
        asset_type=asset_fields.pop("asset_type", Asset.ASSET_STOCK),
        currency=currency,
        current_price=Decimal(price),
        **asset_fields,
    )
    return Position.objects.create(
        portfolio=portfolio,
        asset=asset,
        quantity=Decimal(qty),
        average_cost=Decimal(cost),
        first_purchase_date=date(2026, 1, 2),
    )


@pytest.fixture
def portfolio(user):
    return Portfolio.objects.create(user=user, name="Main")


@pytest.mark.django_db
class TestSingleCurrency:
    def test_brl_only_portfolio_totals_in_brl(self, portfolio):
        _position(portfolio, "PETR4", "", "37.85", "100", "30", exchange="B3")
        _position(
            portfolio,
            "MXRF11",
            "",
            "9.73",
            "200",
            "10",
            asset_type=Asset.ASSET_FII,
        )
        assert portfolio.base_currency == "BRL"
        assert portfolio.total_value == Decimal("5731.00")
        assert portfolio.total_cost_basis == Decimal(5000)
        assert portfolio.total_return == Decimal("731.00")
        assert portfolio.value_by_currency() == {"BRL": Decimal("5731.00")}

    def test_blank_currency_counts_as_usd(self, portfolio):
        _position(portfolio, "AAPL", "", "190", "2", "150", exchange="NASDAQ")
        assert portfolio.base_currency == "USD"
        assert portfolio.total_value == Decimal(380)

    def test_empty_portfolio(self, portfolio):
        assert portfolio.total_value == Decimal(0)
        assert portfolio.value_by_currency() == {}
        assert portfolio.base_currency is None


@pytest.mark.django_db
class TestMixedCurrencies:
    @pytest.fixture
    def mixed(self, portfolio):
        _position(
            portfolio, "AAPL", "USD", "190", "2", "150", exchange="NASDAQ"
        )
        _position(portfolio, "PETR4", "", "37.85", "100", "30", exchange="B3")
        return portfolio

    def test_totals_are_not_added_across_currencies(self, mixed):
        assert mixed.total_value is None
        assert mixed.total_cost_basis is None
        assert mixed.total_return is None
        assert mixed.total_return_percentage is None
        assert mixed.base_currency is None

    def test_per_currency_subtotals(self, mixed):
        assert mixed.value_by_currency() == {
            "BRL": Decimal("3785.00"),
            "USD": Decimal(380),
        }
        assert mixed.cost_basis_by_currency() == {
            "BRL": Decimal(3000),
            "USD": Decimal(300),
        }

    def test_serializers_render_subtotals_not_a_sum(self, mixed):
        for serializer_class in (
            PortfolioListSerializer,
            PortfolioDetailSerializer,
        ):
            data = serializer_class(mixed).data
            assert data["total_value"] is None
            assert data["currency"] is None
            assert data["value_by_currency"] == {
                "BRL": "3785.00",
                "USD": "380.00",
            }

    def test_allocation_percentages_are_per_currency(self, mixed, user):
        client = APIClient()
        client.force_authenticate(user)
        response = client.get(f"/api/portfolios/{mixed.pk}/allocation/")
        assert response.status_code == 200, response.content
        rows = {row["asset_symbol"]: row for row in response.json()}
        assert rows["AAPL"]["currency"] == "USD"
        assert rows["PETR4"]["currency"] == "BRL"
        # Each is 100% of its own currency bucket.
        assert Decimal(rows["AAPL"]["percentage"]) == Decimal("100.00")
        assert Decimal(rows["PETR4"]["percentage"]) == Decimal("100.00")

    def test_tesouro_position_valued_in_brl(self, portfolio):
        _position(
            portfolio,
            "TESOURO-SELIC-01032031",
            "",
            "18925.53",
            "0.5",
            "18000",
            asset_type=Asset.ASSET_TESOURO,
            external_id="tesouro-selic-01032031",
            maturity_date=date(2031, 3, 1),
        )
        assert portfolio.value_by_currency() == {"BRL": Decimal("9462.765")}
