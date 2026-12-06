"""Tests for the IRPF file exporters, including a byte-for-byte golden file.

To regenerate the golden files after an intended change, run:

    UPDATE_IRPF_GOLDEN=1 pytest tests/test_irpf_export.py

and review the diff of ``tests/fixtures/irpf_golden/`` before committing.
"""

import importlib.util
import io
import os
import zipfile
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest

from personal_finance.tax.irpf_engine import (
    AssetInfo,
    IncomeEvent,
    Trade,
    compute_irpf,
)
from personal_finance.tax.irpf_export import (
    build_csv_files,
    build_xlsx,
    build_zip,
    format_brl,
    format_qty,
)

pytestmark = [pytest.mark.tax]

GOLDEN = Path(__file__).parent / "fixtures" / "irpf_golden"
GENERATED_ON = date(2027, 3, 1)


def sample_payload():
    assets = {
        "PETR4": AssetInfo(
            "PETR4", "PETR4", "Petrobras PN", "acao", "33.000.167/0001-01"
        ),
        "HGLG11": AssetInfo("HGLG11", "HGLG11", "CSHG Logística", "fii"),
    }
    trades = [
        Trade(date(2025, 6, 2), "PETR4", "XP", "buy", D(1000), D(10)),
        Trade(date(2026, 2, 10), "PETR4", "XP", "sell", D(500), D(45)),
        Trade(date(2026, 3, 3), "HGLG11", "XP", "buy", D(10), D(100)),
        Trade(date(2026, 3, 3), "HGLG11", "XP", "sell", D(10), D(90)),
    ]
    incomes = [
        IncomeEvent(date(2026, 4, 1), "PETR4", "dividend", D("1234.56")),
        IncomeEvent(date(2026, 5, 1), "PETR4", "jcp", D(500), D(75)),
    ]
    return compute_irpf(2026, assets, trades, incomes)


def test_format_brl():
    assert format_brl("1234567.891") == "1.234.567,89"
    assert format_brl("-20.5") == "-20,50"
    assert format_brl("") == ""
    assert format_qty("100.50000000") == "100,5"


def test_csv_files_match_golden():
    files = build_csv_files(sample_payload(), GENERATED_ON)
    if os.environ.get("UPDATE_IRPF_GOLDEN"):
        GOLDEN.mkdir(parents=True, exist_ok=True)
        for name, content in files.items():
            (GOLDEN / name).write_bytes(content)
    expected = sorted(p.name for p in GOLDEN.glob("*.csv"))
    assert sorted(files) == expected
    for name, content in files.items():
        assert content == (GOLDEN / name).read_bytes(), name


def test_csv_uses_semicolons_and_brazilian_numbers():
    files = build_csv_files(sample_payload(), GENERATED_ON)
    text = files["irpf-2026-bens_e_direitos.csv"].decode("utf-8-sig")
    # 500 PETR4 left at average cost 10.00 -> 5.000,00
    assert "PETR4;Petrobras PN;33.000.167/0001-01;1000;10.000,00;500;" in text
    assert ";5.000,00;10,00;" in text


def test_file_names_carry_no_personal_data():
    for name in build_csv_files(sample_payload(), GENERATED_ON):
        assert name.startswith("irpf-2026-")


def test_zip_is_deterministic_and_contains_xlsx():
    payload = sample_payload()
    first = build_zip(payload, GENERATED_ON, include_xlsx=False)
    second = build_zip(payload, GENERATED_ON, include_xlsx=False)
    assert first == second
    with zipfile.ZipFile(io.BytesIO(build_zip(payload, GENERATED_ON))) as z:
        assert "irpf-2026-darf.csv" in z.namelist()
        # The workbook is bundled only when openpyxl is installed.
        has_openpyxl = importlib.util.find_spec("openpyxl") is not None
        assert ("irpf-2026.xlsx" in z.namelist()) is has_openpyxl


def test_xlsx_has_one_sheet_per_section():
    openpyxl = pytest.importorskip("openpyxl")
    workbook = openpyxl.load_workbook(
        io.BytesIO(build_xlsx(sample_payload(), GENERATED_ON))
    )
    assert workbook.sheetnames == [
        "Resumo",
        "Bens e Direitos",
        "Rendimentos Isentos",
        "Tributação Exclusiva",
        "Renda Variável",
        "DARF",
        "Retenção Dividendos",
        "Roteiro",
    ]
    sheet = workbook["Bens e Direitos"]
    values = [row for row in sheet.iter_rows(values_only=True)]
    data = values[-1]
    assert data[1] == "PETR4"
    assert D(str(data[7])) == D(5000)
