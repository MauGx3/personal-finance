from datetime import date
from decimal import Decimal
from unittest import mock

import pytest

from personal_finance.dividends import services
from personal_finance.dividends.models import DividendReceipt
from personal_finance.dividends.models import ProventoEvent

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("personal_finance.dividends.tests.urls"),
]

RECEIPTS_URL = "/api/dividends/receipts/"
EVENTS_URL = "/api/dividends/events/"
SUMMARY_URL = "/api/dividends/receipts/summary/"


def _event(asset, provento_type="DIVIDENDO", amount="1", paid_on=None):
    return ProventoEvent.objects.create(
        asset=asset,
        provento_type=provento_type,
        amount_per_share=Decimal(amount),
        ex_date=date(2026, 3, 2),
        payment_date=paid_on or date(2026, 3, 20),
    )


def _hold(
    make_asset, make_position, user, symbol, portfolio_name="Carteira BR"
):
    asset = make_asset(symbol)
    position = make_position(
        user, asset, [("BUY", 100, date(2026, 1, 10))], portfolio_name
    )
    return asset, position


def test_anonymous_forbidden(client):
    assert client.get(RECEIPTS_URL).status_code == 403


def test_receipts_scoped_to_user(
    client, make_asset, make_position, owner, other_user
):
    mine, _ = _hold(make_asset, make_position, owner, "PETR4")
    theirs, _ = _hold(make_asset, make_position, other_user, "VALE3")
    services.generate_receipts(_event(mine))
    services.generate_receipts(_event(theirs))
    other_receipt = DividendReceipt.objects.get(event__asset=theirs)
    client.force_login(owner)

    with mock.patch.object(services, "today", return_value=date(2026, 3, 19)):
        receipts = client.get(RECEIPTS_URL).json()
    events = client.get(EVENTS_URL).json()

    assert [row["asset_symbol"] for row in receipts] == ["PETR4"]
    assert receipts[0]["status"] == "EXPECTED"
    assert receipts[0]["portfolio_name"] == "Carteira BR"
    assert client.get(f"{RECEIPTS_URL}{other_receipt.pk}/").status_code == 404
    assert [row["asset_symbol"] for row in events] == ["PETR4"]


def test_summary_response(client, make_asset, make_position, owner):
    holdings = [
        ("PETR4", "DIVIDENDO", "1", date(2026, 3, 20)),
        ("ITUB4", "JCP", "0.5", date(2026, 4, 1)),
        ("MXRF11", "RENDIMENTO", "0.3", date(2026, 4, 15)),
    ]
    for symbol, provento_type, amount, paid_on in holdings:
        asset, _ = _hold(make_asset, make_position, owner, symbol)
        services.generate_receipts(
            _event(asset, provento_type, amount, paid_on)
        )
    jcp = DividendReceipt.objects.get(event__provento_type="JCP")
    jcp.tax_withheld = Decimal("7.50")
    jcp.save()
    client.force_login(owner)

    with mock.patch.object(services, "today", return_value=date(2026, 12, 16)):
        body = client.get(SUMMARY_URL, {"year": 2026}).json()

    by_month = [
        {"month": m, "gross": "0.00", "net": "0.00"} for m in range(1, 13)
    ]
    by_month[2] = {"month": 3, "gross": "100.00", "net": "100.00"}
    by_month[3] = {"month": 4, "gross": "80.00", "net": "72.50"}
    assert body == {
        "year": 2026,
        "currency": "BRL",
        "portfolio": None,
        "gross_total": "180.00",
        "tax_withheld_total": "7.50",
        "net_total": "172.50",
        "by_type": {
            "DIVIDENDO": "100.00",
            "JCP": "50.00",
            "RENDIMENTO": "30.00",
            "OUTRO": "0.00",
        },
        "by_month": by_month,
        "receipt_count": 3,
    }


def test_summary_validation(
    client, make_asset, make_position, owner, other_user
):
    _, their_position = _hold(make_asset, make_position, other_user, "VALE3")
    client.force_login(owner)

    missing = client.get(SUMMARY_URL)
    bad = client.get(SUMMARY_URL, {"year": "abc"})
    foreign = client.get(
        SUMMARY_URL, {"year": 2026, "portfolio": their_position.portfolio_id}
    )

    assert missing.status_code == 400
    assert missing.json() == {"detail": "year is required"}
    assert bad.status_code == 400
    assert foreign.status_code == 404
