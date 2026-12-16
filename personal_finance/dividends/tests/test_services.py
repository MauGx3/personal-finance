from datetime import date
from decimal import Decimal

import pytest

from personal_finance.dividends import services
from personal_finance.dividends.models import DividendReceipt, ProventoEvent
from personal_finance.portfolios.models import Transaction

pytestmark = pytest.mark.django_db

EX_DATE = date(2026, 3, 2)


def _event(asset, provento_type="DIVIDENDO", amount="0.5", **overrides):
    fields = {
        "asset": asset,
        "provento_type": provento_type,
        "amount_per_share": Decimal(amount),
        "ex_date": EX_DATE,
        "payment_date": date(2026, 3, 20),
    }
    fields.update(overrides)
    return ProventoEvent.objects.create(**fields)


def test_shares_held_before_ex_date(make_asset, make_position, owner):
    position = make_position(
        owner,
        make_asset("PETR4"),
        [
            ("BUY", 150, date(2026, 1, 10)),
            ("SELL", 50, date(2026, 2, 1)),
            ("BUY", 30, EX_DATE),
        ],
    )
    assert services.shares_held_before(position, EX_DATE) == Decimal("100")


def test_unsupported_history_skipped(
    make_asset, make_position, owner, other_user
):
    asset = make_asset("PETR4")
    split_position = make_position(
        owner,
        asset,
        [("BUY", 100, date(2026, 1, 10)), ("SPLIT", 100, date(2026, 2, 1))],
    )
    empty_position = make_position(other_user, asset)
    event = _event(asset)

    report = services.generate_receipts(event)

    assert DividendReceipt.objects.count() == 0
    assert report.created == 0
    assert (
        f"PETR4 position {split_position.pk}: SPLIT before ex_date 2026-03-02"
        in report.messages
    )
    assert (
        f"PETR4 position {empty_position.pk}: no transactions"
        in report.messages
    )


def test_generate_is_idempotent(make_asset, make_position, owner):
    asset = make_asset("PETR4")
    position = make_position(owner, asset, [("BUY", 100, date(2026, 1, 10))])
    event = _event(asset)

    first = services.generate_receipts(event)
    assert (first.created, first.updated, first.deleted) == (1, 0, 0)
    receipt = DividendReceipt.objects.get()
    assert receipt.gross_amount == Decimal("50.00")
    receipt.tax_withheld = Decimal("7.50")
    receipt.save()

    second = services.generate_receipts(event)
    assert (second.created, second.updated, second.deleted) == (0, 0, 0)
    receipt.refresh_from_db()
    assert receipt.tax_withheld == Decimal("7.50")
    assert receipt.net_amount == Decimal("42.50")

    Transaction.objects.create(
        position=position,
        transaction_type="SELL",
        quantity=Decimal("100"),
        price=Decimal("10"),
        transaction_date=date(2026, 2, 15),
    )
    third = services.generate_receipts(event)
    assert (third.created, third.updated, third.deleted) == (0, 0, 1)
    assert DividendReceipt.objects.count() == 0


def test_summarize_paid_only(make_asset, make_position, owner):
    holdings = [
        ("PETR4", "DIVIDENDO", "1", date(2026, 3, 20)),
        ("ITUB4", "JCP", "0.5", date(2026, 4, 1)),
        ("MXRF11", "RENDIMENTO", "0.3", date(2026, 4, 15)),
        ("VALE3", "DIVIDENDO", "2", date(2026, 12, 20)),  # after as_of
    ]
    for symbol, provento_type, amount, paid_on in holdings:
        asset = make_asset(symbol)
        make_position(owner, asset, [("BUY", 100, date(2026, 1, 10))])
        services.generate_receipts(
            _event(
                asset,
                provento_type=provento_type,
                amount=amount,
                payment_date=paid_on,
            )
        )
    jcp = DividendReceipt.objects.get(event__provento_type="JCP")
    jcp.tax_withheld = Decimal("7.50")
    jcp.save()

    summary = services.summarize(owner, 2026, as_of=date(2026, 12, 16))

    assert summary["gross_total"] == Decimal("180.00")
    assert summary["tax_withheld_total"] == Decimal("7.50")
    assert summary["net_total"] == Decimal("172.50")
    assert summary["by_type"] == {
        "DIVIDENDO": Decimal("100.00"),
        "JCP": Decimal("50.00"),
        "RENDIMENTO": Decimal("30.00"),
        "OUTRO": Decimal("0.00"),
    }
    assert summary["receipt_count"] == 3
    assert len(summary["by_month"]) == 12
    assert summary["by_month"][3] == {
        "month": 4,
        "gross": Decimal("80.00"),
        "net": Decimal("72.50"),
    }
