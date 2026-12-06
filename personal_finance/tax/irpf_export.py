"""File builders for the IRPF payload: CSV files, an XLSX workbook, a zip.

CSV conventions: ``;`` as the separator and Brazilian number formatting
(``1.234,56``), which is what Excel and LibreOffice expect in a pt-BR
locale, UTF-8 with BOM, ISO dates, and rows already sorted by the engine.
For the same payload and generation date the output is byte-identical, so a
regenerated export can be diffed against the one used to file.

File names never contain a CPF or any other personal identifier.
"""

from __future__ import annotations

import csv
import io
import zipfile
from datetime import date
from decimal import Decimal

from .irpf_engine import format_brl
from .irpf_rules import (
    CATEGORY_COMMON,
    CATEGORY_DAY_TRADE,
    CATEGORY_FII,
)

CATEGORY_LABELS = {
    CATEGORY_COMMON: "Operações comuns",
    CATEGORY_DAY_TRADE: "Day trade",
    CATEGORY_FII: "FII/Fiagro",
}

MONEY = "money"
QTY = "qty"
TEXT = "text"
BOOL = "bool"
CATEGORY = "category"
PERCENT = "percent"

# (file stem, sheet title, payload key, [(column title, field, kind)])
SECTIONS = [
    (
        "bens_e_direitos",
        "Bens e Direitos",
        "bens_e_direitos",
        [
            ("Grupo-Código", "code", TEXT),
            ("Ativo", "symbol", TEXT),
            ("Nome", "name", TEXT),
            ("CNPJ", "cnpj", TEXT),
            ("Qtd. 31/12 ano anterior", "quantity_previous", QTY),
            ("Situação 31/12 ano anterior (R$)", "cost_previous", MONEY),
            ("Qtd. 31/12 ano", "quantity_current", QTY),
            ("Situação 31/12 ano (R$)", "cost_current", MONEY),
            ("Custo médio (R$)", "average_cost_current", MONEY),
            ("Discriminação", "discriminacao", TEXT),
        ],
    ),
    (
        "rendimentos_isentos",
        "Rendimentos Isentos",
        "rendimentos_isentos",
        [
            ("Código", "code", TEXT),
            ("Descrição", "description", TEXT),
            ("Ativo", "symbol", TEXT),
            ("Fonte pagadora", "name", TEXT),
            ("CNPJ", "payer_cnpj", TEXT),
            ("Valor (R$)", "amount", MONEY),
        ],
    ),
    (
        "tributacao_exclusiva",
        "Tributação Exclusiva",
        "tributacao_exclusiva",
        [
            ("Código", "code", TEXT),
            ("Descrição", "description", TEXT),
            ("Ativo", "symbol", TEXT),
            ("Fonte pagadora", "name", TEXT),
            ("CNPJ", "payer_cnpj", TEXT),
            ("Bruto (R$)", "gross", MONEY),
            ("IRRF (R$)", "irrf", MONEY),
            ("IRRF estimado", "irrf_is_estimate", BOOL),
            ("Líquido a declarar (R$)", "net", MONEY),
        ],
    ),
    (
        "renda_variavel_mensal",
        "Renda Variável",
        "renda_variavel_mensal",
        [
            ("Mês", "month", TEXT),
            ("Categoria", "category", CATEGORY),
            ("Vendas (R$)", "sales", MONEY),
            ("Vendas de ações (R$)", "stock_sales", MONEY),
            ("Mês isento (ações)", "exempt_month", BOOL),
            ("Ganho isento em ações (R$)", "exempt_stock_gain", MONEY),
            ("Resultado (R$)", "result", MONEY),
            ("Prejuízo a compensar no início (R$)", "loss_carry_start", MONEY),
            ("Prejuízo compensado (R$)", "loss_compensated", MONEY),
            ("Base de cálculo (R$)", "taxable_base", MONEY),
            ("Alíquota", "rate", PERCENT),
            ("Imposto (R$)", "tax", MONEY),
            ("Prejuízo a compensar no fim (R$)", "loss_carry_end", MONEY),
        ],
    ),
    (
        "darf",
        "DARF",
        "darf",
        [
            ("Mês de apuração", "month", TEXT),
            ("Código", "darf_code", TEXT),
            ("Imposto devido (R$)", "tax_due", MONEY),
            ("IRRF estimado no mês (R$)", "irrf_withheld_estimate", MONEY),
            ("IRRF compensado (R$)", "irrf_offset", MONEY),
            (
                "Saldo < R$ 10 do mês anterior (R$)",
                "carried_from_previous",
                MONEY,
            ),
            ("Valor do DARF (R$)", "darf_amount", MONEY),
            (
                "Saldo < R$ 10 para o mês seguinte (R$)",
                "carried_to_next",
                MONEY,
            ),
            ("Vencimento", "due_date", TEXT),
        ],
    ),
    (
        "retencao_dividendos",
        "Retenção Dividendos",
        "dividend_withholding",
        [
            ("Mês", "month", TEXT),
            ("Ativo", "symbol", TEXT),
            ("CNPJ", "payer_cnpj", TEXT),
            ("Dividendos no mês (R$)", "dividends", MONEY),
            ("IRRF esperado 10% (R$)", "expected_irrf", MONEY),
            ("IRRF registrado (R$)", "recorded_irrf", MONEY),
        ],
    ),
]

CHECKLIST = [
    (
        "Bens e Direitos",
        (
            "Um item por ativo, com o grupo-código da planilha. Informe a "
            "situação em 31/12 pelo custo de aquisição, nunca pelo valor de "
            "mercado, e copie a discriminação."
        ),
    ),
    (
        "Rendimentos Isentos e Não Tributáveis",
        (
            "Código 09 para dividendos, um lançamento por fonte pagadora; "
            "código 20 para o total de ganhos isentos em ações; rendimentos de "
            "FII no código indicado na planilha."
        ),
    ),
    (
        "Rendimentos Sujeitos à Tributação Exclusiva/Definitiva",
        (
            "Código 10 para JCP, pelo valor líquido do informe da empresa ou "
            "da corretora. Valores marcados como estimados devem ser trocados "
            "pelos do informe."
        ),
    ),
    (
        "Renda Variável - Operações Comuns/Day-Trade",
        (
            "Preencha mês a mês o resultado, o prejuízo a compensar, o IRRF e o "
            "imposto pago, usando a aba Renda Variável e a aba DARF."
        ),
    ),
    (
        "Renda Variável - Operações em FII ou Fiagro",
        "Use as linhas da categoria FII/Fiagro da aba Renda Variável.",
    ),
    (
        "Imposto Pago/Retido",
        (
            "O IRRF não compensado durante o ano aparece no resumo; confirme o "
            "valor nas notas de corretagem antes de informar."
        ),
    ),
    (
        "Dividendos acima de R$ 50 mil (Lei 15.270/2025)",
        (
            "Se houver linhas na aba Retenção Dividendos, confira o IRRF de 10% "
            "no informe da empresa; ele entra no cálculo do imposto mínimo "
            "(IRPFM) da declaração."
        ),
    ),
]


def format_qty(value: str | Decimal) -> str:
    """Format a quantity with a comma decimal mark, no grouping."""
    if value in ("", None):
        return ""
    return format(Decimal(value).normalize(), "f").replace(".", ",")


def _cell_text(value, kind: str) -> str:
    if kind == MONEY:
        return format_brl(value)
    if kind == QTY:
        return format_qty(value)
    if kind == BOOL:
        if value is None:
            return ""
        return "Sim" if value else "Não"
    if kind == PERCENT:
        if value in ("", None):
            return ""
        return format_qty(Decimal(value) * 100) + "%"
    if kind == CATEGORY:
        return CATEGORY_LABELS.get(value, value)
    return "" if value is None else str(value)


def _header(payload: dict, title: str, generated_on: date) -> list[list[str]]:
    meta = payload["meta"]
    return [
        ["Relatório", f"IRPF - ano-calendário {meta['tax_year']} - {title}"],
        ["Gerado em", generated_on.isoformat()],
        ["Códigos conferidos com", meta["codes_verified_against"]],
        ["Aviso", meta["disclaimer"]],
        [],
    ]


def _write_csv(rows: list[list[str]]) -> bytes:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerows(rows)
    return ("﻿" + buffer.getvalue()).encode("utf-8")


def _summary_rows(payload: dict) -> list[list[str]]:
    totals = payload["totals"]
    rows = [
        ["Item", "Valor"],
        ["Dividendos recebidos (R$)", format_brl(totals["dividends"])],
        [
            "Ganhos isentos em ações - código 20 (R$)",
            format_brl(totals["exempt_stock_gains"]),
        ],
        ["Total de DARFs 6015 (R$)", format_brl(totals["darf_total"])],
        [
            "Saldo de imposto < R$ 10 ainda não pago (R$)",
            format_brl(totals["darf_pending_below_minimum"]),
        ],
        [
            "IRRF não compensado no ano (R$)",
            format_brl(totals["irrf_not_offset"]),
        ],
    ]
    for label, key in (
        ("Prejuízo a compensar em 01/01", "loss_carry_opening"),
        ("Prejuízo a compensar em 31/12", "loss_carry_closing"),
    ):
        for cat, value in totals[key].items():
            rows.append(
                [
                    f"{label} - {CATEGORY_LABELS.get(cat, cat)} (R$)",
                    format_brl(value),
                ]
            )
    rows.append([])
    rows.append(["Avisos"])
    for warning in payload["meta"]["warnings"]:
        rows.append([warning])
    return rows


def build_csv_files(
    payload: dict, generated_on: date | None = None
) -> dict[str, bytes]:
    """Return ``{file name: bytes}`` for every CSV of the export."""
    generated_on = generated_on or date.today()
    year = payload["meta"]["tax_year"]
    files: dict[str, bytes] = {}
    for stem, title, key, columns in SECTIONS:
        rows = _header(payload, title, generated_on)
        rows.append([col for col, _, _ in columns])
        for item in payload[key]:
            rows.append(
                [
                    _cell_text(item.get(field), kind)
                    for _, field, kind in columns
                ]
            )
        files[f"irpf-{year}-{stem}.csv"] = _write_csv(rows)

    rows = _header(payload, "Resumo", generated_on) + _summary_rows(payload)
    files[f"irpf-{year}-resumo.csv"] = _write_csv(rows)

    rows = _header(payload, "Roteiro de preenchimento", generated_on)
    rows.append(["Ficha", "O que preencher"])
    rows.extend([list(item) for item in CHECKLIST])
    files[f"irpf-{year}-roteiro.csv"] = _write_csv(rows)
    return dict(sorted(files.items()))


def build_xlsx(payload: dict, generated_on: date | None = None) -> bytes:
    """Return the workbook (needs ``openpyxl``)."""
    from datetime import datetime

    from openpyxl import Workbook
    from openpyxl.styles import Font

    generated_on = generated_on or date.today()
    stamp = datetime(generated_on.year, generated_on.month, generated_on.day)
    wb = Workbook()
    wb.properties.created = stamp
    wb.properties.modified = stamp
    wb.properties.creator = "personal-finance"
    bold = Font(bold=True)

    def add_header(ws, title):
        for row in _header(payload, title, generated_on):
            ws.append(row)

    summary = wb.active
    summary.title = "Resumo"
    add_header(summary, "Resumo")
    for row in _summary_rows(payload):
        summary.append(row)

    for _stem, title, key, columns in SECTIONS:
        ws = wb.create_sheet(title[:31])
        add_header(ws, title)
        ws.append([col for col, _, _ in columns])
        for cell in ws[ws.max_row]:
            cell.font = bold
        for item in payload[key]:
            values = []
            for _, field, kind in columns:
                value = item.get(field)
                if kind in (MONEY, QTY) and value not in ("", None):
                    values.append(Decimal(value))
                else:
                    values.append(_cell_text(value, kind))
            ws.append(values)
            for cell, (_, _, kind) in zip(ws[ws.max_row], columns):
                if kind == MONEY:
                    cell.number_format = "#,##0.00"

    ws = wb.create_sheet("Roteiro")
    add_header(ws, "Roteiro de preenchimento")
    ws.append(["Ficha", "O que preencher"])
    for item in CHECKLIST:
        ws.append(list(item))

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def build_zip(
    payload: dict,
    generated_on: date | None = None,
    include_xlsx: bool = True,
) -> bytes:
    """Bundle the CSV files (and the workbook, if available) in a zip."""
    generated_on = generated_on or date.today()
    files = build_csv_files(payload, generated_on)
    if include_xlsx:
        try:
            year = payload["meta"]["tax_year"]
            files[f"irpf-{year}.xlsx"] = build_xlsx(payload, generated_on)
        except ImportError:
            pass
    stamp = (generated_on.year, generated_on.month, generated_on.day, 0, 0, 0)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, files[name])
    return buffer.getvalue()
