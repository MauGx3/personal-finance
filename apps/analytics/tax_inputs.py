"""Figures for the yearly income tax return (IRPF), taken from the ledger.

This module gathers inputs only. It applies no rate, exemption or loss
offset: those rules change and depend on the investor (see AGENTS.md). For a
calendar year it gives:

* each asset's position at average cost on 31 December of the year before and
  of the year itself, the two columns of "Bens e Direitos";
* income received in the year, per asset and type (dividends, JCP, other);
* sales and realized gain per month, per asset class.

Amounts stay in each asset's own currency; nothing is converted.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from apps.assets.models import Asset, AssetClass
from apps.core.money import ZERO
from apps.portfolios.models import INCOME_KINDS, Portfolio, Transaction, TransactionKind
from apps.portfolios.services.positions import PositionError, compute_position

from .reports import MonthlyRealized, _ledgers, realized_by_month


@dataclass
class YearEndPosition:
    """Quantity and cost of one asset at the end of the previous year and of this one."""

    asset: Asset
    quantity_before: Decimal = ZERO
    cost_before: Decimal = ZERO
    quantity_end: Decimal = ZERO
    cost_end: Decimal = ZERO

    @property
    def asset_class_label(self) -> str:
        return dict(AssetClass.choices).get(self.asset.asset_class, self.asset.asset_class)


@dataclass
class YearIncome:
    asset: Asset
    kind: str
    currency: str
    amount: Decimal = ZERO

    @property
    def kind_label(self) -> str:
        return dict(TransactionKind.choices).get(self.kind, self.kind)


@dataclass
class TaxInputs:
    year: int
    positions: list[YearEndPosition] = field(default_factory=list)
    income: list[YearIncome] = field(default_factory=list)
    sales: list[MonthlyRealized] = field(default_factory=list)
    # Assets whose ledger cannot be replayed (e.g. a sale larger than the
    # position): they are left out of positions and sales, and listed here.
    ledger_errors: list[Asset] = field(default_factory=list)


def _cost_on(entries: list[Transaction], day: date) -> tuple[Decimal, Decimal]:
    """Quantity and cost basis after every entry up to and including ``day``."""
    position = compute_position(e for e in entries if e.trade_date <= day)
    return position.quantity, position.cost_basis


def year_end_positions(
    portfolios: Iterable[Portfolio], year: int
) -> tuple[list[YearEndPosition], list[Asset]]:
    """Positions on 31/12 of ``year - 1`` and ``year``, summed across portfolios.

    Each portfolio's ledger is replayed on its own, as in the other reports,
    and the results for the same asset are added up. Assets held on neither
    date are left out.
    """
    before, end = date(year - 1, 12, 31), date(year, 12, 31)
    rows: dict[int, YearEndPosition] = {}
    errors: dict[int, Asset] = {}
    for entries in _ledgers(portfolios).values():
        asset = entries[0].asset
        try:
            quantity_before, cost_before = _cost_on(entries, before)
            quantity_end, cost_end = _cost_on(entries, end)
        except PositionError:
            errors[asset.pk] = asset
            continue
        if not (quantity_before or quantity_end):
            continue
        row = rows.setdefault(asset.pk, YearEndPosition(asset))
        row.quantity_before += quantity_before
        row.cost_before += cost_before
        row.quantity_end += quantity_end
        row.cost_end += cost_end
    for asset_id in errors:
        rows.pop(asset_id, None)
    positions = sorted(rows.values(), key=lambda r: (r.asset.asset_class, r.asset.ticker))
    return positions, sorted(errors.values(), key=lambda a: a.ticker)


def income_in_year(portfolios: Iterable[Portfolio], year: int) -> list[YearIncome]:
    """Income received in ``year``, per asset, type and currency."""
    rows: dict[tuple[int, str, str], YearIncome] = {}
    transactions = Transaction.objects.filter(
        portfolio__in=list(portfolios), kind__in=INCOME_KINDS, trade_date__year=year
    ).select_related("asset")
    for transaction in transactions:
        currency = transaction.currency or transaction.asset.currency
        key = (transaction.asset_id, transaction.kind, currency)
        row = rows.setdefault(key, YearIncome(transaction.asset, transaction.kind, currency))
        row.amount += transaction.amount
    return sorted(rows.values(), key=lambda r: (r.kind, r.asset.ticker, r.currency))


def tax_inputs(portfolios: Iterable[Portfolio], year: int) -> TaxInputs:
    """Everything the yearly report shows, for the given portfolios and year."""
    portfolios = list(portfolios)
    positions, errors = year_end_positions(portfolios, year)
    sales = sorted(
        (row for row in realized_by_month(portfolios) if row.month.year == year),
        key=lambda r: (r.month, r.asset_class, r.currency),
    )
    return TaxInputs(
        year=year,
        positions=positions,
        income=income_in_year(portfolios, year),
        sales=sales,
        ledger_errors=errors,
    )


def available_years(portfolios: Iterable[Portfolio], today: date) -> list[int]:
    """Years from the first transaction to ``today``'s, newest first.

    Years after the last trade are included: positions carry over into them.
    """
    first = (
        Transaction.objects.filter(portfolio__in=list(portfolios))
        .order_by("trade_date")
        .values_list("trade_date", flat=True)
        .first()
    )
    if first is None:
        return []
    return list(range(today.year, first.year - 1, -1))
