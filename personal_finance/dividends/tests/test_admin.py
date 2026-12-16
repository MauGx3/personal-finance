from datetime import date
from decimal import Decimal

import pytest
from django.urls import reverse

from personal_finance.dividends.models import DividendReceipt
from personal_finance.dividends.models import ProventoEvent

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("personal_finance.dividends.tests.urls"),
]


def test_admin_pages_and_action(
    client, django_user_model, make_asset, make_position, owner
):
    admin_user = django_user_model.objects.create_superuser(
        username="admin", password="x", email="admin@example.com"
    )
    client.force_login(admin_user)
    asset = make_asset("PETR4")
    make_position(owner, asset, [("BUY", 100, date(2026, 1, 10))])
    event = ProventoEvent.objects.create(
        asset=asset,
        provento_type=ProventoEvent.ProventoType.DIVIDENDO,
        amount_per_share=Decimal("0.5"),
        ex_date=date(2026, 3, 2),
        payment_date=date(2026, 3, 20),
    )

    for name in ("proventoevent", "dividendreceipt"):
        url = reverse(f"admin:dividends_{name}_changelist")
        assert client.get(url).status_code == 200

    response = client.post(
        reverse("admin:dividends_proventoevent_changelist"),
        {"action": "regenerate_receipts", "_selected_action": [event.pk]},
    )

    assert response.status_code == 302
    assert DividendReceipt.objects.filter(event=event).count() == 1
