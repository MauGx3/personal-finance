"""Shared fixtures for the dividends tests (synthetic data only)."""

from datetime import date
from decimal import Decimal

import pytest

from personal_finance.assets.models import Asset
from personal_finance.portfolios.models import Portfolio
from personal_finance.portfolios.models import Position
from personal_finance.portfolios.models import Transaction


@pytest.fixture
def owner(django_user_model):
    return django_user_model.objects.create_user(
        username="owner", password="x"
    )


@pytest.fixture
def other_user(django_user_model):
    return django_user_model.objects.create_user(
        username="other", password="x"
    )


@pytest.fixture
def make_asset(db):
    def _make(symbol, currency="BRL", asset_type=Asset.ASSET_STOCK):
        return Asset.objects.create(
            symbol=symbol,
            name=symbol,
            asset_type=asset_type,
            currency=currency,
            exchange="B3",
        )

    return _make


@pytest.fixture
def make_position(db):
    """Create a position and BUY/SELL transactions.

    ``trades`` is a list of ``(transaction_type, quantity, date)`` tuples.
    """

    def _make(user, asset, trades=(), portfolio_name="Carteira BR"):
        portfolio, _ = Portfolio.objects.get_or_create(
            user=user, name=portfolio_name
        )
        position = Position.objects.create(
            portfolio=portfolio,
            asset=asset,
            quantity=Decimal("0"),
            average_cost=Decimal("0"),
            first_purchase_date=date(2026, 1, 2),
        )
        for transaction_type, quantity, when in trades:
            Transaction.objects.create(
                position=position,
                transaction_type=transaction_type,
                quantity=Decimal(str(quantity)),
                price=Decimal("10"),
                transaction_date=when,
            )
        return position

    return _make
