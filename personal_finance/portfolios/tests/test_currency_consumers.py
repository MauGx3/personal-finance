"""Analytics and dashboard summary handle portfolios in several currencies."""

from datetime import date
from decimal import Decimal

import pytest
from django.test import Client
from django.urls import reverse

from personal_finance.analytics.services import PerformanceAnalytics
from personal_finance.assets.models import Asset
from personal_finance.portfolios.models import Portfolio, Position


def _position(portfolio, symbol, exchange, price, qty, sector=""):
    asset = Asset.objects.create(
        symbol=symbol,
        asset_type=Asset.ASSET_STOCK,
        exchange=exchange,
        currency="USD" if exchange != "B3" else "",
        current_price=Decimal(price),
        sector=sector,
    )
    Position.objects.create(
        portfolio=portfolio,
        asset=asset,
        quantity=Decimal(qty),
        average_cost=Decimal(price),
        first_purchase_date=date(2026, 1, 2),
    )


@pytest.mark.django_db
class TestAnalyticsAllocation:
    def test_single_currency_unchanged(self, user):
        portfolio = Portfolio.objects.create(user=user, name="BR")
        _position(portfolio, "PETR4", "B3", "40", "75", sector="Energy")
        _position(portfolio, "ITUB4", "B3", "25", "40", sector="Financials")
        result = PerformanceAnalytics().calculate_portfolio_allocation(
            portfolio
        )
        assert result["currency"] == {"BRL": 100.0}
        assert result["individual_assets"] == {"PETR4": 75.0, "ITUB4": 25.0}
        assert result["multi_currency"] is False

    def test_mixed_currencies_weighted_within_each_currency(self, user):
        portfolio = Portfolio.objects.create(user=user, name="Mixed")
        _position(portfolio, "AAPL", "NASDAQ", "200", "1")
        _position(portfolio, "MSFT", "NASDAQ", "100", "2")
        _position(portfolio, "PETR4", "B3", "40", "10")
        result = PerformanceAnalytics().calculate_portfolio_allocation(
            portfolio
        )
        assert result["multi_currency"] is True
        assert result["individual_assets"] == {
            "AAPL": 50.0,
            "MSFT": 50.0,
            "PETR4": 100.0,
        }
        assert result["currency"] == {}
        assert result["currency_values"] == {"BRL": "400.00", "USD": "400.00"}


@pytest.mark.django_db
class TestDashboardSummary:
    def test_summary_reports_value_per_currency(self, user):
        us = Portfolio.objects.create(user=user, name="US")
        br = Portfolio.objects.create(user=user, name="BR")
        _position(us, "AAPL", "NASDAQ", "200", "1")
        _position(br, "PETR4", "B3", "40", "10")
        client = Client()
        client.force_login(user)
        response = client.get(reverse("visualization:dashboard_summary_api"))
        assert response.status_code == 200, response.content
        data = response.json()
        assert data["total_value"] is None
        assert data["value_by_currency"] == {"BRL": 400.0, "USD": 200.0}

    def test_summary_single_currency_total(self, user):
        br = Portfolio.objects.create(user=user, name="BR")
        _position(br, "PETR4", "B3", "40", "10")
        client = Client()
        client.force_login(user)
        data = client.get(
            reverse("visualization:dashboard_summary_api")
        ).json()
        assert data["total_value"] == 400.0
        assert data["currency"] == "BRL"
