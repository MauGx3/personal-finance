"""Yearly tax inputs: year-end positions, income in the year, monthly sales."""

from datetime import date
from decimal import Decimal

import pytest
from django.urls import reverse

from apps.analytics.tax_inputs import available_years, tax_inputs
from apps.portfolios.models import Portfolio

pytestmark = pytest.mark.django_db


def test_positions_at_both_year_ends(portfolio, petr4, aapl, trade):
    trade(petr4, "BUY", "2023-06-01", 100, 20, fees=10)  # cost 2010
    trade(petr4, "BUY", "2024-02-01", 100, 30)  # avg (2010 + 3000) / 200
    trade(petr4, "SELL", "2024-08-01", 50, 40)
    trade(aapl, "BUY", "2024-12-31", 2, 150)  # last day counts
    trade(aapl, "BUY", "2025-01-02", 1, 150)  # next year: ignored

    inputs = tax_inputs([portfolio], 2024)

    rows = {row.asset.ticker: row for row in inputs.positions}
    assert (rows["PETR4"].quantity_before, rows["PETR4"].cost_before) == (100, Decimal("2010"))
    assert rows["PETR4"].quantity_end == 150
    assert rows["PETR4"].cost_end == Decimal("5010") / 200 * 150
    assert (rows["AAPL"].quantity_before, rows["AAPL"].quantity_end) == (0, 2)
    assert rows["AAPL"].cost_end == Decimal("300")
    assert rows["PETR4"].asset_class_label == "Stock"
    assert not inputs.ledger_errors


def test_assets_sold_out_before_the_year_are_left_out(portfolio, petr4, trade):
    trade(petr4, "BUY", "2022-01-10", 10, 20)
    trade(petr4, "SELL", "2022-05-10", 10, 25)
    assert tax_inputs([portfolio], 2024).positions == []


def test_asset_sold_out_during_the_year_shows_zero_at_year_end(portfolio, petr4, trade):
    trade(petr4, "BUY", "2023-01-10", 10, 20)
    trade(petr4, "SELL", "2024-05-10", 10, 25)
    (row,) = tax_inputs([portfolio], 2024).positions
    assert (row.quantity_before, row.cost_before, row.quantity_end, row.cost_end) == (
        10,
        Decimal("200"),
        0,
        0,
    )


def test_positions_add_up_across_portfolios(user, portfolio, petr4, trade):
    other = Portfolio.objects.create(user=user, name="Other")
    trade(petr4, "BUY", "2024-01-10", 10, 20)
    trade(petr4, "BUY", "2024-01-10", 5, 40, portfolio=other)
    (row,) = tax_inputs([portfolio, other], 2024).positions
    assert (row.quantity_end, row.cost_end) == (15, Decimal("400"))
    (row,) = tax_inputs([other], 2024).positions
    assert row.quantity_end == 5


def test_inconsistent_ledger_is_listed_not_counted(portfolio, petr4, aapl, trade):
    trade(petr4, "BUY", "2024-01-10", 10, 20)
    trade(aapl, "SELL", "2024-03-01", 1, 100)
    inputs = tax_inputs([portfolio], 2024)
    assert [row.asset.ticker for row in inputs.positions] == ["PETR4"]
    assert [asset.ticker for asset in inputs.ledger_errors] == ["AAPL"]


def test_income_in_the_year_per_asset_and_type(portfolio, petr4, aapl, trade):
    trade(petr4, "DIVIDEND", "2024-03-05", amount=10)
    trade(petr4, "DIVIDEND", "2024-11-25", amount=5)
    trade(petr4, "JCP", "2024-06-25", amount=2)
    trade(aapl, "DIVIDEND", "2024-02-15", amount=1, currency="USD")
    trade(petr4, "DIVIDEND", "2023-12-29", amount=99)  # other year

    income = tax_inputs([portfolio], 2024).income

    assert [(r.kind, r.asset.ticker, r.currency, r.amount) for r in income] == [
        ("DIVIDEND", "AAPL", "USD", Decimal("1")),
        ("DIVIDEND", "PETR4", "BRL", Decimal("15")),
        ("JCP", "PETR4", "BRL", Decimal("2")),
    ]
    assert income[2].kind_label == "Interest on equity (JCP)"


def test_sales_are_the_months_of_the_year_oldest_first(portfolio, petr4, trade):
    trade(petr4, "BUY", "2023-01-10", 100, 20)
    trade(petr4, "SELL", "2023-12-05", 10, 30)  # other year
    trade(petr4, "SELL", "2024-03-05", 10, 30)
    trade(petr4, "SELL", "2024-01-20", 10, 25)
    sales = tax_inputs([portfolio], 2024).sales
    assert [(r.month, r.sales, r.gain) for r in sales] == [
        (date(2024, 1, 1), Decimal("250"), Decimal("50")),
        (date(2024, 3, 1), Decimal("300"), Decimal("100")),
    ]


def test_empty_portfolio(portfolio):
    inputs = tax_inputs([portfolio], 2024)
    assert (inputs.positions, inputs.income, inputs.sales) == ([], [], [])
    assert available_years([portfolio], date(2026, 5, 1)) == []


def test_available_years_run_from_first_trade_to_today(portfolio, petr4, trade):
    trade(petr4, "BUY", "2023-06-01", 1, 10)
    assert available_years([portfolio], date(2026, 5, 1)) == [2026, 2025, 2024, 2023]


@pytest.fixture
def web(client, user):
    client.force_login(user)
    return client


def test_annual_page_requires_login(client):
    response = client.get(reverse("analytics:annual"))
    assert response.status_code == 302 and response.url.startswith("/login/")


def test_annual_page_shows_the_year(web, portfolio, petr4, trade):
    trade(petr4, "BUY", "2023-06-01", 100, 20)
    trade(petr4, "SELL", "2024-03-05", 10, 30)
    trade(petr4, "DIVIDEND", "2024-04-05", amount=7)
    content = web.get(reverse("analytics:annual"), {"year": "2024"}).content.decode()
    assert "Tax inputs for 2024" in content
    assert "31/12/2023" in content and "R$\xa02.000,00" in content
    assert "R$\xa07,00" in content and "03/2024" in content


@pytest.mark.parametrize("year", ["abc", "-1", "99999", ""])
def test_annual_page_falls_back_to_last_year_on_a_bad_year(web, portfolio, year):
    from django.utils import timezone

    response = web.get(reverse("analytics:annual"), {"year": year})
    assert response.status_code == 200
    assert response.context["inputs"].year == timezone.localdate().year - 1


def test_annual_csv_downloads(web, portfolio, petr4, trade):
    trade(petr4, "BUY", "2023-06-01", 100, 20)
    trade(petr4, "SELL", "2024-03-05", 10, 30)
    trade(petr4, "DIVIDEND", "2024-04-05", amount=7)
    url = reverse("analytics:annual")

    positions = web.get(url, {"year": "2024", "download": "positions"})
    assert positions["Content-Type"].startswith("text/csv")
    assert 'filename="tax-inputs-2024-positions.csv"' in positions["Content-Disposition"]
    lines = positions.content.decode().splitlines()
    assert (
        lines[0]
        == "ticker,name,asset_class,currency,quantity_2023,cost_2023,quantity_2024,cost_2024"
    )
    assert lines[1] == "PETR4,,STOCK,BRL,100,2000.00,90,1800.00"

    income = web.get(url, {"year": "2024", "download": "income"}).content.decode()
    assert income.splitlines()[1] == "PETR4,,DIVIDEND,BRL,7.00"
    sales = web.get(url, {"year": "2024", "download": "sales"}).content.decode()
    assert sales.splitlines()[1] == "2024-03,STOCK,BRL,300.00,100.00"


def test_unknown_download_section_shows_the_page(web, portfolio):
    response = web.get(reverse("analytics:annual"), {"download": "../etc"})
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/html")


def test_annual_page_only_shows_own_portfolios(web, other_user, petr4, trade):
    theirs = Portfolio.objects.create(user=other_user, name="Theirs")
    trade(petr4, "BUY", "2023-06-01", 100, 20, portfolio=theirs)
    response = web.get(reverse("analytics:annual"), {"year": "2024"})
    assert response.context["inputs"].positions == []
    assert web.get(reverse("analytics:annual"), {"portfolio": theirs.pk}).status_code == 404
