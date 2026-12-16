"""Import B3 provento events from a CSV file and generate receipts.

Usage: python manage.py import_proventos <path> [--dry-run]

Rows are reported by row number only; the header is row 1.
"""

import csv
from datetime import date
from decimal import Decimal
from decimal import InvalidOperation

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand
from django.core.management.base import CommandError
from django.db import transaction

from personal_finance.assets.models import Asset
from personal_finance.dividends.models import ProventoEvent
from personal_finance.dividends.services import GenerationReport
from personal_finance.dividends.services import generate_receipts

EXPECTED_HEADER = [
    "symbol",
    "provento_type",
    "amount_per_share",
    "ex_date",
    "record_date",
    "payment_date",
]


class RowError(Exception):
    """A row that cannot be imported; the message is safe to print."""


class _DryRunRollback(Exception):
    pass


def _parse_date(value: str) -> date | None:
    value = value.strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise RowError(f"invalid date '{value}'") from exc


def _parse_row(row: dict) -> dict:
    symbol = (row.get("symbol") or "").strip().upper()
    matches = list(Asset.objects.filter(symbol=symbol)[:2])
    if not matches:
        raise RowError(f"unknown asset '{symbol}'")
    if len(matches) > 1:
        raise RowError(f"ambiguous asset '{symbol}'")

    provento_type = (row.get("provento_type") or "").strip().upper()
    if provento_type not in ProventoEvent.ProventoType.values:
        raise RowError(f"invalid provento_type '{provento_type}'")

    raw_amount = (row.get("amount_per_share") or "").strip()
    try:
        amount = Decimal(raw_amount)
    except InvalidOperation as exc:
        raise RowError(f"invalid amount '{raw_amount}'") from exc
    if not amount.is_finite():
        raise RowError(f"invalid amount '{raw_amount}'")

    ex_date = _parse_date(row.get("ex_date") or "")
    if ex_date is None:
        raise RowError("invalid date ''")
    return {
        "asset": matches[0],
        "provento_type": provento_type,
        "amount_per_share": amount,
        "ex_date": ex_date,
        "record_date": _parse_date(row.get("record_date") or ""),
        "payment_date": _parse_date(row.get("payment_date") or ""),
    }


def _first_message(error: ValidationError) -> str:
    return error.messages[0] if error.messages else "invalid row"


class Command(BaseCommand):
    help = "Import provento events (B3) from a CSV file and generate receipts."

    def add_arguments(self, parser):
        parser.add_argument("path", help="CSV file with the documented header")
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Run everything, print the counts, then roll back.",
        )

    def handle(self, *args, **options):
        counts = {"created": 0, "updated": 0, "unchanged": 0, "errors": 0}
        receipts = GenerationReport()
        try:
            with transaction.atomic():
                self._import(options["path"], counts, receipts)
                if options["dry_run"]:
                    raise _DryRunRollback
        except _DryRunRollback:
            pass

        self.stdout.write(
            "events: created={created} updated={updated} "
            "unchanged={unchanged} errors={errors}".format(**counts)
        )
        self.stdout.write(
            f"receipts: created={receipts.created} "
            f"updated={receipts.updated} deleted={receipts.deleted}"
        )
        if counts["errors"]:
            raise CommandError(f"{counts['errors']} row(s) failed")

    def _import(self, path, counts, receipts):
        try:
            handle = open(path, encoding="utf-8-sig", newline="")
        except OSError as exc:
            raise CommandError(f"cannot open '{path}'") from exc
        with handle:
            reader = csv.DictReader(handle)
            if reader.fieldnames != EXPECTED_HEADER:
                raise CommandError("unexpected header")
            for row_number, row in enumerate(reader, start=2):
                try:
                    event, status = self._upsert(row)
                except RowError as exc:
                    counts["errors"] += 1
                    self.stdout.write(f"row {row_number}: {exc}")
                    continue
                counts[status] += 1
                if status != "unchanged":
                    report = generate_receipts(event)
                    receipts.created += report.created
                    receipts.updated += report.updated
                    receipts.deleted += report.deleted
                    for message in report.messages:
                        self.stdout.write(message)

    def _upsert(self, row):
        values = _parse_row(row)
        key = {
            name: values[name]
            for name in (
                "asset",
                "provento_type",
                "ex_date",
                "amount_per_share",
            )
        }
        event = ProventoEvent.objects.filter(**key).first()
        if event is None:
            event = ProventoEvent(source=ProventoEvent.Source.CSV, **values)
            status = "created"
        else:
            changed = (
                event.record_date != values["record_date"]
                or event.payment_date != values["payment_date"]
            )
            if not changed:
                return event, "unchanged"
            event.record_date = values["record_date"]
            event.payment_date = values["payment_date"]
            status = "updated"
        try:
            event.full_clean()
        except ValidationError as exc:
            raise RowError(_first_message(exc)) from exc
        event.save()
        return event, status
