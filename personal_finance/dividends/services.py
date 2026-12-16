"""Entitlement, receipt generation and summaries for proventos.

Only B3 equities and FIIs in BRL are covered. A position's entitlement is the
number of shares bought minus shares sold strictly before the ex-date.
Positions with splits, mergers or inconsistent history are skipped with a
message instead of guessing.
"""

from dataclasses import dataclass
from dataclasses import field
from datetime import date
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from personal_finance.dividends.models import CENT
from personal_finance.dividends.models import DividendReceipt
from personal_finance.dividends.models import ProventoEvent
from personal_finance.dividends.models import compute_gross
from personal_finance.portfolios.models import Position
from personal_finance.portfolios.models import Transaction

ZERO = Decimal("0")
UNSUPPORTED_TYPES = (
    Transaction.TransactionType.SPLIT,
    Transaction.TransactionType.MERGER,
)


class UnsupportedHistoryError(ValueError):
    """Raised when a position's history cannot give a reliable share count."""


@dataclass
class GenerationReport:
    created: int = 0
    updated: int = 0
    deleted: int = 0
    messages: list[str] = field(default_factory=list)


def today() -> date:
    """Return the current local date (patched in tests)."""
    if settings.USE_TZ:
        return timezone.localdate()
    return date.today()


def shares_held_before(position, ex_date: date) -> Decimal:
    """Return BUY minus SELL quantities dated before ``ex_date``."""
    transactions = list(position.transactions.all())
    if not transactions:
        raise UnsupportedHistoryError("no transactions")
    shares = ZERO
    for trade in transactions:
        if trade.transaction_date >= ex_date:
            continue
        if trade.transaction_type in UNSUPPORTED_TYPES:
            raise UnsupportedHistoryError(
                f"{trade.transaction_type} before ex_date {ex_date.isoformat()}"
            )
        if trade.transaction_type == Transaction.TransactionType.BUY:
            shares += trade.quantity
        elif trade.transaction_type == Transaction.TransactionType.SELL:
            shares -= trade.quantity
    if shares < 0:
        raise UnsupportedHistoryError(
            f"negative quantity before ex_date {ex_date.isoformat()}"
        )
    return shares


@transaction.atomic
def generate_receipts(event: ProventoEvent) -> GenerationReport:
    """Create, update or delete receipts so they match current holdings."""
    report = GenerationReport()
    symbol = event.asset.symbol
    existing = {
        receipt.position_id: receipt for receipt in event.receipts.all()
    }
    positions = Position.objects.filter(asset=event.asset).prefetch_related(
        "transactions"
    )
    for position in positions.order_by("pk"):
        prefix = f"{symbol} position {position.pk}"
        receipt = existing.get(position.pk)
        try:
            shares = shares_held_before(position, event.ex_date)
        except UnsupportedHistoryError as exc:
            report.messages.append(f"{prefix}: {exc}")
            if receipt is not None:
                receipt.delete()
                report.deleted += 1
            continue

        if shares == 0:
            if receipt is not None:
                receipt.delete()
                report.deleted += 1
            continue

        if receipt is None:
            DividendReceipt.objects.create(
                event=event, position=position, shares=shares
            )
            report.created += 1
            continue

        gross = compute_gross(shares, event.amount_per_share)
        if receipt.shares == shares and receipt.gross_amount == gross:
            continue
        receipt.shares = shares
        if receipt.tax_withheld > gross:
            receipt.tax_withheld = ZERO
            report.messages.append(f"{prefix}: tax_withheld reset to 0")
        receipt.save()
        report.updated += 1
    return report


def _money(value) -> Decimal:
    return (value or ZERO).quantize(CENT)


def summarize(
    user, year: int, portfolio=None, as_of: date | None = None
) -> dict:
    """Totals of receipts paid in ``year`` on or before ``as_of``."""
    as_of = as_of or today()
    receipts = DividendReceipt.objects.filter(
        position__portfolio__user=user,
        event__payment_date__year=year,
        event__payment_date__lte=as_of,
    ).select_related("event")
    if portfolio is not None:
        receipts = receipts.filter(position__portfolio=portfolio)

    gross_total = tax_total = net_total = ZERO
    by_type = {choice: ZERO for choice in ProventoEvent.ProventoType.values}
    months = {month: [ZERO, ZERO] for month in range(1, 13)}
    count = 0
    for receipt in receipts:
        count += 1
        gross_total += receipt.gross_amount
        tax_total += receipt.tax_withheld
        net_total += receipt.net_amount
        by_type[receipt.event.provento_type] += receipt.gross_amount
        month = months[receipt.event.payment_date.month]
        month[0] += receipt.gross_amount
        month[1] += receipt.net_amount

    return {
        "year": year,
        "currency": "BRL",
        "portfolio": portfolio.pk if portfolio is not None else None,
        "gross_total": _money(gross_total),
        "tax_withheld_total": _money(tax_total),
        "net_total": _money(net_total),
        "by_type": {key: _money(value) for key, value in by_type.items()},
        "by_month": [
            {"month": month, "gross": _money(gross), "net": _money(net)}
            for month, (gross, net) in months.items()
        ],
        "receipt_count": count,
    }
