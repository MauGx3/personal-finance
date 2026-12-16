from datetime import date
from io import StringIO

import pytest
from django.core.management import CommandError
from django.core.management import call_command

from personal_finance.dividends.models import DividendReceipt
from personal_finance.dividends.models import ProventoEvent

pytestmark = pytest.mark.django_db

HEADER = (
    "symbol,provento_type,amount_per_share,ex_date,record_date,payment_date\n"
)
VALID_ROWS = (
    "PETR4,DIVIDENDO,1.2345,2026-03-02,2026-02-27,2026-03-20\n"
    "ITUB4,JCP,0.5,2026-03-02,,2026-04-01\n"
)


@pytest.fixture
def holdings(make_asset, make_position, owner):
    petr4 = make_asset("PETR4")
    itub4 = make_asset("ITUB4")
    make_position(owner, petr4, [("BUY", 100, date(2026, 1, 10))])
    make_position(owner, itub4, [("BUY", 200, date(2026, 1, 10))])


def _write(tmp_path, body):
    path = tmp_path / "proventos.csv"
    path.write_text(HEADER + body, encoding="utf-8")
    return path


def _run(path, *args):
    out = StringIO()
    call_command("import_proventos", str(path), *args, stdout=out)
    return out.getvalue()


def test_import_creates_events_and_receipts(tmp_path, holdings):
    output = _run(_write(tmp_path, VALID_ROWS))

    assert "events: created=2 updated=0 unchanged=0 errors=0" in output
    assert "receipts: created=2 updated=0 deleted=0" in output
    assert (
        ProventoEvent.objects.filter(source=ProventoEvent.Source.CSV).count()
        == 2
    )
    assert DividendReceipt.objects.count() == 2


def test_reimport_is_idempotent(tmp_path, holdings):
    path = _write(tmp_path, VALID_ROWS)
    _run(path)

    output = _run(path)

    assert "events: created=0 updated=0 unchanged=2 errors=0" in output
    assert ProventoEvent.objects.count() == 2
    assert DividendReceipt.objects.count() == 2


def test_bad_row_reported(tmp_path, holdings):
    path = _write(tmp_path, VALID_ROWS + "XPTO3,DIVIDENDO,0.1,2026-03-02,,\n")
    out = StringIO()

    with pytest.raises(CommandError, match=r"1 row\(s\) failed"):
        call_command("import_proventos", str(path), stdout=out)

    output = out.getvalue()
    assert "row 4: unknown asset 'XPTO3'" in output
    assert "events: created=2 updated=0 unchanged=0 errors=1" in output
    assert ProventoEvent.objects.count() == 2


def test_dry_run_writes_nothing(tmp_path, holdings):
    output = _run(_write(tmp_path, VALID_ROWS), "--dry-run")

    assert "events: created=2 updated=0 unchanged=0 errors=0" in output
    assert "receipts: created=2 updated=0 deleted=0" in output
    assert ProventoEvent.objects.count() == 0
    assert DividendReceipt.objects.count() == 0


def test_unexpected_header(tmp_path):
    path = tmp_path / "bad.csv"
    path.write_text("ticker,amount\nPETR4,1\n", encoding="utf-8")

    with pytest.raises(CommandError, match="unexpected header"):
        call_command("import_proventos", str(path))
