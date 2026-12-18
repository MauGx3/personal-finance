import csv
from decimal import Decimal

from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone

from apps.core.money import quantize_money
from apps.core.views import selected_portfolios
from apps.portfolios.models import Portfolio

from .reports import income_by_month, realized_by_month
from .tax_inputs import TaxInputs, available_years, tax_inputs


@login_required
def reports(request):
    portfolios, selected = selected_portfolios(request)
    context = {
        "all_portfolios": Portfolio.objects.filter(user=request.user),
        "selected": selected,
        "realized": realized_by_month(portfolios),
        "income": income_by_month(portfolios),
    }
    return render(request, "analytics/reports.html", context)


def _requested_year(raw: str | None, default: int) -> int:
    """The ``?year=`` value when it is a plausible year, else ``default``."""
    if raw and raw.isdigit() and 1900 <= int(raw) <= 2999:
        return int(raw)
    return default


def _qty(value: Decimal) -> str:
    """``90.00000000`` -> ``90``; fractions kept, never in exponent form."""
    return format(value.normalize(), "f") if value else "0"


def _cents(value: Decimal) -> str:
    return str(quantize_money(value))


def _csv_rows(inputs: TaxInputs, section: str) -> list[list[object]] | None:
    if section == "positions":
        header = ["ticker", "name", "asset_class", "currency"]
        before, end = inputs.year - 1, inputs.year
        header += [f"quantity_{before}", f"cost_{before}", f"quantity_{end}", f"cost_{end}"]
        return [header] + [
            [
                row.asset.ticker,
                row.asset.name,
                row.asset.asset_class,
                row.asset.currency,
                _qty(row.quantity_before),
                _cents(row.cost_before),
                _qty(row.quantity_end),
                _cents(row.cost_end),
            ]
            for row in inputs.positions
        ]
    if section == "income":
        return [["ticker", "name", "type", "currency", "amount"]] + [
            [row.asset.ticker, row.asset.name, row.kind, row.currency, _cents(row.amount)]
            for row in inputs.income
        ]
    if section == "sales":
        return [["month", "asset_class", "currency", "sales", "realized_gain"]] + [
            [
                row.month.strftime("%Y-%m"),
                row.asset_class,
                row.currency,
                _cents(row.sales),
                _cents(row.gain),
            ]
            for row in inputs.sales
        ]
    return None


@login_required
def annual(request):
    """Yearly figures for the income tax return, with CSV downloads."""
    portfolios, selected = selected_portfolios(request)
    today = timezone.localdate()
    year = _requested_year(request.GET.get("year"), today.year - 1)
    inputs = tax_inputs(portfolios, year)

    section = request.GET.get("download")
    if section:
        rows = _csv_rows(inputs, section)
        if rows is not None:
            response = HttpResponse(content_type="text/csv; charset=utf-8")
            filename = f"tax-inputs-{year}-{section}.csv"
            response["Content-Disposition"] = f'attachment; filename="{filename}"'
            csv.writer(response).writerows(rows)
            return response

    years = available_years(portfolios, today)
    if year not in years:
        years = sorted({*years, year}, reverse=True)
    context = {
        "all_portfolios": Portfolio.objects.filter(user=request.user),
        "selected": selected,
        "inputs": inputs,
        "years": years,
    }
    return render(request, "analytics/annual.html", context)
