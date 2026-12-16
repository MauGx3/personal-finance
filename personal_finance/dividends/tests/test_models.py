from datetime import date
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db import transaction

from personal_finance.dividends.models import DividendReceipt, ProventoEvent

pytestmark = pytest.mark.django_db


def _event(asset, **overrides):
    fields = {
        "asset": asset,
        "provento_type": ProventoEvent.ProventoType.DIVIDENDO,
        "amount_per_share": Decimal("0.5"),
        "ex_date": date(2026, 3, 2),
        "record_date": date(2026, 2, 27),
        "payment_date": date(2026, 3, 20),
    }
    fields.update(overrides)
    return ProventoEvent(**fields)


def test_duplicate_event_rejected(make_asset):
    asset = make_asset("PETR4")
    _event(asset).save()
    with pytest.raises(IntegrityError), transaction.atomic():
        _event(asset, payment_date=date(2026, 3, 25)).save()
    _event(asset, amount_per_share=Decimal("0.6")).save()
    assert ProventoEvent.objects.count() == 2


def test_event_date_rules(make_asset):
    asset = make_asset("PETR4")
    with pytest.raises(ValidationError):
        _event(asset, record_date=date(2026, 3, 2)).full_clean()
    with pytest.raises(ValidationError):
        _event(asset, payment_date=date(2026, 3, 1)).full_clean()
    _event(asset).full_clean()


def test_event_rejects_non_brl_asset(make_asset):
    with pytest.raises(ValidationError):
        _event(make_asset("AAPL", currency="USD")).full_clean()
    _event(make_asset("VALE3", currency="")).full_clean()


def test_receipt_amounts(make_asset, make_position, owner):
    asset = make_asset("PETR4")
    event = _event(asset, amount_per_share=Decimal("0.123456789"))
    event.save()
    position = make_position(owner, asset, [("BUY", 100, date(2026, 1, 10))])
    receipt = DividendReceipt.objects.create(
        event=event,
        position=position,
        shares=Decimal("100"),
        tax_withheld=Decimal("1.00"),
    )
    receipt.refresh_from_db()
    assert receipt.gross_amount == Decimal("12.35")
    assert receipt.net_amount == Decimal("11.35")


def test_receipt_rules(make_asset, make_position, owner):
    asset = make_asset("PETR4")
    event = _event(asset)
    event.save()
    position = make_position(owner, asset, [("BUY", 10, date(2026, 1, 10))])
    too_much_tax = DividendReceipt(
        event=event,
        position=position,
        shares=Decimal("10"),
        tax_withheld=Decimal("5.01"),
    )
    with pytest.raises(ValidationError):
        too_much_tax.full_clean()
    DividendReceipt.objects.create(
        event=event, position=position, shares=Decimal("10")
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        DividendReceipt.objects.create(
            event=event, position=position, shares=Decimal("10")
        )
