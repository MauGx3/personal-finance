"""Brazilian IRPF calculation engine (pure Python, no Django).

Takes plain trades and income events and returns a JSON-serialisable
payload with one section per DIRPF area. The Django adapter in
``irpf_service`` builds the inputs from the database; the exporters in
``irpf_export`` turn the payload into files.

Rules implemented (see ``irpf_rules`` for the numbers and their sources):

* Average acquisition cost per asset across all brokers, fees included in
  the cost of buys and deducted from the proceeds of sells. This is a
  separate code path from the US FIFO/LIFO tax lots on purpose.
* Day trade: on each date, per broker and asset, the matched quantity
  (min of bought and sold) is a day trade. It is valued at that day's
  average buy and sell prices and never touches the position's average
  cost. The rest of the day's buys or sells are ordinary operations.
* Monthly apuration in three categories: common operations, day trade and
  FII. Losses only offset later gains of the same category and carry
  forward without a time limit.
* Spot stock sales exemption: if the month's gross sales of stocks in
  common operations (all brokers) are at most R$ 20.000, a stock *gain*
  that month is exempt (DIRPF code 20); a stock *loss* still counts.
  ETFs, BDRs, FIIs and day trades never get the exemption.
* IRRF "dedo-duro" is estimated (0,005% of common sales and 1% of the
  positive day-trade result, per broker and day, waived when ≤ R$ 1). It is
  offset against tax due in the same year; day-trade IRRF only against
  day-trade tax. What is left at year end is reported for the annual
  adjustment.
* DARF 6015 per month; amounts under R$ 10 roll into the next month.
* Bens e Direitos at acquisition cost (never market value) on 31/12 of the
  previous and the current year.
* Dividends per payer, JCP (exclusive taxation) and FII income; for years
  with Lei nº 15.270/2025 in force, months where one payer's dividends
  exceed R$ 50.000 are flagged with the expected 10% withholding.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from . import irpf_rules as r

ZERO = Decimal("0")
CENT = Decimal("0.01")
QTY = Decimal("0.00000001")


def money(value: Decimal) -> Decimal:
    """Round to cents, half up."""
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _s(value: Decimal) -> str:
    return format(money(value), "f")


def format_brl(value, places: int = 2) -> str:
    """Format a decimal as ``1.234,56`` (no currency symbol)."""
    if value in ("", None):
        return ""
    text = f"{Decimal(value):,.{places}f}"
    return text.replace(",", "_").replace(".", ",").replace("_", ".")


def _q(value: Decimal) -> str:
    text = format(value.quantize(QTY).normalize(), "f")
    return text if text != "-0" else "0"


# --------------------------------------------------------------------------
# Inputs
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class AssetInfo:
    """An asset as the export needs it."""

    key: str
    symbol: str
    name: str
    asset_class: str
    cnpj: str = ""


@dataclass(frozen=True)
class Trade:
    """A buy, a sell, or a split/bonus (shares added at no cost).

    ``side`` is ``"buy"``, ``"sell"`` or ``"split"``. ``broker`` is the
    custody account; day trades are only matched within one broker.
    """

    trade_date: date
    asset_key: str
    broker: str
    side: str
    quantity: Decimal
    price: Decimal = ZERO
    fees: Decimal = ZERO


@dataclass(frozen=True)
class IncomeEvent:
    """A dividend, JCP or FII distribution paid on ``payment_date``."""

    payment_date: date
    asset_key: str
    kind: str
    gross: Decimal
    irrf: Decimal = ZERO


# --------------------------------------------------------------------------
# Engine
# --------------------------------------------------------------------------


@dataclass
class _Month:
    stock_sales: Decimal = ZERO  # gross common-operation stock sales
    stock_result: Decimal = ZERO
    other_common_result: Decimal = ZERO
    common_sales: Decimal = ZERO  # all common sales (stocks, ETF, BDR)
    day_trade_result: Decimal = ZERO
    day_trade_sales: Decimal = ZERO
    fii_result: Decimal = ZERO
    fii_sales: Decimal = ZERO
    irrf_common: Decimal = ZERO
    irrf_day_trade: Decimal = ZERO


class IrpfEngine:
    """Compute the IRPF payload for one calendar year."""

    def __init__(
        self,
        year: int,
        assets: dict[str, AssetInfo],
        trades: list[Trade],
        incomes: list[IncomeEvent],
    ) -> None:
        self.year = year
        self.rules = r.rules_for(year)
        self.assets = assets
        self.trades = trades
        self.incomes = incomes
        self.warnings: list[str] = []
        self._qty: dict[str, Decimal] = defaultdict(lambda: ZERO)
        self._cost: dict[str, Decimal] = defaultdict(lambda: ZERO)
        self._months: dict[tuple[int, int], _Month] = defaultdict(_Month)
        self._snapshots: dict[int, dict[str, tuple[Decimal, Decimal]]] = {}

    # -- trades ------------------------------------------------------------

    def _asset(self, key: str) -> AssetInfo:
        try:
            return self.assets[key]
        except KeyError as exc:
            raise ValueError(f"Unknown asset key {key!r} in trades") from exc

    def _snapshot(self, year: int) -> None:
        self._snapshots[year] = {
            key: (self._qty[key], self._cost[key])
            for key in sorted(self._qty)
            if self._qty[key] != ZERO
        }

    def _process_trades(self) -> None:
        end = date(self.year, 12, 31)
        by_date: dict[date, list[Trade]] = defaultdict(list)
        for trade in self.trades:
            if trade.side not in ("buy", "sell", "split"):
                raise ValueError(f"Unknown trade side {trade.side!r}")
            if trade.quantity <= ZERO:
                raise ValueError("Trade quantity must be positive")
            if trade.trade_date <= end:
                by_date[trade.trade_date].append(trade)

        prev_year_end = date(self.year - 1, 12, 31)
        snapped_prev = False
        for day in sorted(by_date):
            if not snapped_prev and day > prev_year_end:
                self._snapshot(self.year - 1)
                snapped_prev = True
            self._process_day(day, by_date[day])
        if not snapped_prev:
            self._snapshot(self.year - 1)
        self._snapshot(self.year)

    def _process_day(self, day: date, trades: list[Trade]) -> None:
        month = self._months[(day.year, day.month)]
        groups: dict[tuple[str, str], list[Trade]] = defaultdict(list)
        for trade in trades:
            if trade.side == "split":
                # Splits and bonus shares: more shares, same total cost.
                self._qty[trade.asset_key] += trade.quantity
                continue
            groups[(trade.broker, trade.asset_key)].append(trade)

        remaining_buys: list[tuple[str, Decimal, Decimal]] = []
        remaining_sells: list[tuple[str, str, Decimal, Decimal, Decimal]] = []
        sales_by_broker: dict[str, Decimal] = defaultdict(lambda: ZERO)
        dt_by_broker: dict[str, Decimal] = defaultdict(lambda: ZERO)

        for broker, key in sorted(groups):
            asset = self._asset(key)
            buys = [t for t in groups[(broker, key)] if t.side == "buy"]
            sells = [t for t in groups[(broker, key)] if t.side == "sell"]
            buy_qty = sum((t.quantity for t in buys), ZERO)
            sell_qty = sum((t.quantity for t in sells), ZERO)
            buy_unit = sell_unit = sell_gross_unit = ZERO
            if buy_qty:
                buy_unit = (
                    sum((t.quantity * t.price + t.fees for t in buys), ZERO)
                    / buy_qty
                )
            if sell_qty:
                gross = sum((t.quantity * t.price for t in sells), ZERO)
                fees = sum((t.fees for t in sells), ZERO)
                sell_unit = (gross - fees) / sell_qty
                sell_gross_unit = gross / sell_qty

            dt_qty = min(buy_qty, sell_qty)
            if dt_qty > ZERO:
                result = dt_qty * (sell_unit - buy_unit)
                dt_sales = dt_qty * sell_gross_unit
                if asset.asset_class == r.ASSET_FII:
                    month.fii_result += result
                    month.fii_sales += dt_sales
                else:
                    month.day_trade_result += result
                    month.day_trade_sales += dt_sales
                    dt_by_broker[broker] += result
            if buy_qty > dt_qty:
                remaining_buys.append((key, buy_qty - dt_qty, buy_unit))
            if sell_qty > dt_qty:
                qty = sell_qty - dt_qty
                remaining_sells.append(
                    (broker, key, qty, sell_unit, sell_gross_unit)
                )

        # Buys first, so a buy at one broker and a sell at another on the
        # same day use the updated average cost.
        for key, qty, unit in remaining_buys:
            self._qty[key] += qty
            self._cost[key] += qty * unit

        for broker, key, qty, unit, gross_unit in remaining_sells:
            asset = self._asset(key)
            held = self._qty[key]
            if held <= ZERO:
                basis = ZERO
                self.warnings.append(
                    f"{day.isoformat()}: venda de {_q(qty)} {asset.symbol} "
                    "sem posição registrada; custo considerado zero."
                )
            elif qty > held:
                basis = self._cost[key]
                self.warnings.append(
                    f"{day.isoformat()}: venda de {_q(qty)} {asset.symbol} "
                    f"maior que a posição ({_q(held)}); o excedente foi "
                    "considerado com custo zero."
                )
            else:
                basis = self._cost[key] * qty / held
            self._qty[key] = held - qty if held > qty else ZERO
            self._cost[key] = self._cost[key] - basis if held > qty else ZERO
            result = qty * unit - basis
            gross = qty * gross_unit
            sales_by_broker[broker] += gross
            if asset.asset_class == r.ASSET_FII:
                month.fii_result += result
                month.fii_sales += gross
            elif asset.asset_class == r.ASSET_STOCK:
                month.stock_result += result
                month.stock_sales += gross
                month.common_sales += gross
            elif asset.asset_class in (r.ASSET_ETF, r.ASSET_BDR):
                month.other_common_result += result
                month.common_sales += gross
            else:
                self.warnings.append(
                    f"{day.isoformat()}: venda de {asset.symbol} "
                    f"({asset.asset_class}) não entra na apuração de renda "
                    "variável; confira o informe do banco/corretora."
                )

        rules = self.rules
        for broker in sorted(sales_by_broker):
            irrf = sales_by_broker[broker] * rules.irrf_common_rate
            if money(irrf) > rules.irrf_minimum:
                month.irrf_common += money(irrf)
        for broker in sorted(dt_by_broker):
            if dt_by_broker[broker] > ZERO:
                irrf = dt_by_broker[broker] * rules.irrf_day_trade_rate
                if money(irrf) > rules.irrf_minimum:
                    month.irrf_day_trade += money(irrf)

    # -- monthly apuration -------------------------------------------------

    def _apurate(self) -> dict:
        months = sorted(self._months)
        start = months[0] if months else (self.year, 1)
        if start > (self.year, 1):
            start = (self.year, 1)
        carry = {
            r.CATEGORY_COMMON: ZERO,
            r.CATEGORY_DAY_TRADE: ZERO,
            r.CATEGORY_FII: ZERO,
        }
        pending_darf = ZERO
        pool_common = pool_dt = ZERO
        monthly_rows: list[dict] = []
        darf_rows: list[dict] = []
        exempt_gain_total = ZERO
        carry_opening: dict[str, Decimal] | None = None
        y, m = start
        while (y, m) <= (self.year, 12):
            if m == 1:
                pool_common = pool_dt = ZERO
            if (y, m) == (self.year, 1):
                carry_opening = dict(carry)
            rules = r.rules_for(y)
            data = self._months.get((y, m), _Month())
            exempt = data.stock_sales <= rules.stock_exemption_monthly_sales
            stock = money(data.stock_result)
            exempt_gain = stock if exempt and stock > ZERO else ZERO
            common_result = money(data.other_common_result) + (
                stock - exempt_gain
            )
            results = {
                r.CATEGORY_COMMON: common_result,
                r.CATEGORY_DAY_TRADE: money(data.day_trade_result),
                r.CATEGORY_FII: money(data.fii_result),
            }
            rates = {
                r.CATEGORY_COMMON: rules.common_rate,
                r.CATEGORY_DAY_TRADE: rules.day_trade_rate,
                r.CATEGORY_FII: rules.fii_rate,
            }
            sales = {
                r.CATEGORY_COMMON: data.common_sales,
                r.CATEGORY_DAY_TRADE: data.day_trade_sales,
                r.CATEGORY_FII: data.fii_sales,
            }
            taxes: dict[str, Decimal] = {}
            in_year = y == self.year
            for cat in (
                r.CATEGORY_COMMON,
                r.CATEGORY_DAY_TRADE,
                r.CATEGORY_FII,
            ):
                result = results[cat]
                carry_start = carry[cat]
                compensated = ZERO
                base = ZERO
                if result > ZERO:
                    compensated = min(carry[cat], result)
                    base = result - compensated
                    carry[cat] -= compensated
                elif result < ZERO:
                    carry[cat] += -result
                tax = money(base * rates[cat])
                taxes[cat] = tax
                if in_year and (sales[cat] or result):
                    monthly_rows.append(
                        {
                            "month": f"{y:04d}-{m:02d}",
                            "category": cat,
                            "sales": _s(sales[cat]),
                            "stock_sales": (
                                _s(data.stock_sales)
                                if cat == r.CATEGORY_COMMON
                                else ""
                            ),
                            "exempt_month": (
                                exempt if cat == r.CATEGORY_COMMON else None
                            ),
                            "exempt_stock_gain": (
                                _s(exempt_gain)
                                if cat == r.CATEGORY_COMMON
                                else ""
                            ),
                            "result": _s(result),
                            "loss_carry_start": _s(carry_start),
                            "loss_compensated": _s(compensated),
                            "taxable_base": _s(base),
                            "rate": format(rates[cat], "f"),
                            "tax": _s(tax),
                            "loss_carry_end": _s(carry[cat]),
                        }
                    )
            if in_year:
                exempt_gain_total += exempt_gain

            pool_common += data.irrf_common
            pool_dt += data.irrf_day_trade
            dt_tax = taxes[r.CATEGORY_DAY_TRADE]
            off_dt = min(pool_dt, dt_tax)
            pool_dt -= off_dt
            other_tax = (
                taxes[r.CATEGORY_COMMON]
                + taxes[r.CATEGORY_FII]
                + (dt_tax - off_dt)
            )
            off_common = min(pool_common, other_tax)
            pool_common -= off_common
            total_tax = sum(taxes.values(), ZERO)
            due = total_tax - off_dt - off_common + pending_darf
            carried_in = pending_darf
            if due < rules.darf_minimum:
                pending_darf = due
                amount = ZERO
            else:
                pending_darf = ZERO
                amount = due
            if in_year and (
                total_tax
                or carried_in
                or data.irrf_common
                or data.irrf_day_trade
            ):
                darf_rows.append(
                    {
                        "month": f"{y:04d}-{m:02d}",
                        "darf_code": rules.darf_code,
                        "tax_due": _s(total_tax),
                        "irrf_withheld_estimate": _s(
                            data.irrf_common + data.irrf_day_trade
                        ),
                        "irrf_offset": _s(off_dt + off_common),
                        "carried_from_previous": _s(carried_in),
                        "darf_amount": _s(amount),
                        "carried_to_next": _s(pending_darf),
                        "due_date": (
                            r.darf_due_date(y, m).isoformat() if amount else ""
                        ),
                    }
                )
            m += 1
            if m == 13:
                y, m = y + 1, 1

        return {
            "monthly": monthly_rows,
            "darf": darf_rows,
            "exempt_gain_total": exempt_gain_total,
            "carry_opening": carry_opening or carry,
            "carry_closing": dict(carry),
            "irrf_leftover": pool_common + pool_dt,
            "darf_pending": pending_darf,
        }

    # -- income ------------------------------------------------------------

    def _income(self) -> dict:
        rules = self.rules
        dividends: dict[str, Decimal] = defaultdict(lambda: ZERO)
        fii_income: dict[str, Decimal] = defaultdict(lambda: ZERO)
        jcp: dict[str, list[Decimal]] = defaultdict(lambda: [ZERO, ZERO])
        monthly_div: dict[tuple[str, str], list[Decimal]] = defaultdict(
            lambda: [ZERO, ZERO]
        )
        for event in self.incomes:
            if event.payment_date.year != self.year:
                continue
            self._asset(event.asset_key)
            if event.kind == r.INCOME_DIVIDEND:
                dividends[event.asset_key] += event.gross
                month_key = (
                    f"{event.payment_date:%Y-%m}",
                    event.asset_key,
                )
                monthly_div[month_key][0] += event.gross
                monthly_div[month_key][1] += event.irrf
            elif event.kind == r.INCOME_FII:
                fii_income[event.asset_key] += event.gross
            elif event.kind == r.INCOME_JCP:
                jcp[event.asset_key][0] += event.gross
                jcp[event.asset_key][1] += event.irrf
            else:
                raise ValueError(f"Unknown income kind {event.kind!r}")

        withholding_rows = []
        threshold = rules.dividend_withholding_threshold
        if threshold is not None:
            for (month, key), (gross, irrf) in sorted(monthly_div.items()):
                if gross > threshold:
                    asset = self.assets[key]
                    withholding_rows.append(
                        {
                            "month": month,
                            "symbol": asset.symbol,
                            "payer_cnpj": asset.cnpj,
                            "dividends": _s(gross),
                            "expected_irrf": _s(
                                gross * rules.dividend_withholding_rate
                            ),
                            "recorded_irrf": _s(irrf),
                        }
                    )

        isentos = []
        code = rules.income_codes[r.INCOME_DIVIDEND]
        for key in sorted(dividends):
            asset = self.assets[key]
            isentos.append(self._income_row(code, asset, dividends[key]))
        code = rules.income_codes[r.INCOME_FII]
        for key in sorted(fii_income):
            asset = self.assets[key]
            isentos.append(self._income_row(code, asset, fii_income[key]))

        exclusiva = []
        code = rules.income_codes[r.INCOME_JCP]
        for key in sorted(jcp):
            asset = self.assets[key]
            gross, irrf = jcp[key]
            estimated = irrf == ZERO
            if estimated:
                irrf = gross * rules.jcp_rate
            exclusiva.append(
                {
                    "ficha": code.ficha,
                    "code": code.code,
                    "description": code.description,
                    "symbol": asset.symbol,
                    "name": asset.name,
                    "payer_cnpj": asset.cnpj,
                    "gross": _s(gross),
                    "irrf": _s(irrf),
                    "irrf_is_estimate": estimated,
                    "net": _s(gross - money(irrf)),
                }
            )
        return {
            "isentos": isentos,
            "exclusiva": exclusiva,
            "withholding": withholding_rows,
            "dividends_total": sum(dividends.values(), ZERO),
        }

    @staticmethod
    def _income_row(code: r.FichaCode, asset: AssetInfo, amount) -> dict:
        return {
            "ficha": code.ficha,
            "code": code.code,
            "description": code.description,
            "symbol": asset.symbol,
            "name": asset.name,
            "payer_cnpj": asset.cnpj,
            "amount": _s(amount),
        }

    # -- positions ---------------------------------------------------------

    def _bens(self) -> list[dict]:
        prev = self._snapshots.get(self.year - 1, {})
        curr = self._snapshots.get(self.year, {})
        rows = []
        for key in sorted(set(prev) | set(curr), key=self._sort_key):
            asset = self.assets[key]
            code = self.rules.bens_codes.get(asset.asset_class)
            q_prev, c_prev = prev.get(key, (ZERO, ZERO))
            q_curr, c_curr = curr.get(key, (ZERO, ZERO))
            rows.append(
                {
                    "ficha": code.ficha if code else "Bens e Direitos",
                    "code": code.code if code else "??",
                    "code_description": code.description if code else "",
                    "symbol": asset.symbol,
                    "name": asset.name,
                    "asset_class": asset.asset_class,
                    "cnpj": asset.cnpj,
                    "quantity_previous": _q(q_prev),
                    "cost_previous": _s(c_prev),
                    "quantity_current": _q(q_curr),
                    "cost_current": _s(c_curr),
                    "average_cost_current": (
                        _s(c_curr / q_curr) if q_curr else "0.00"
                    ),
                    "discriminacao": self._discriminacao(
                        asset, q_curr, c_curr
                    ),
                }
            )
        return rows

    def _sort_key(self, key: str) -> tuple[str, str]:
        asset = self.assets[key]
        return (asset.asset_class, asset.symbol)

    def _discriminacao(self, asset: AssetInfo, qty, cost) -> str:
        if qty == ZERO:
            return (
                f"{asset.symbol} - {asset.name}. Posição zerada em "
                f"31/12/{self.year}."
            )
        avg = money(cost / qty)
        cnpj = f" CNPJ {asset.cnpj}." if asset.cnpj else ""
        quantity = _q(qty).replace(".", ",")
        return (
            f"{quantity} {asset.symbol} - {asset.name}.{cnpj} "
            f"Custo médio R$ {format_brl(avg)}; "
            f"custo total R$ {format_brl(money(cost))}."
        )

    # -- public ------------------------------------------------------------

    def run(self) -> dict:
        """Return the report payload (all money values as strings)."""
        self._process_trades()
        apuration = self._apurate()
        income = self._income()
        rules = self.rules

        isentos = list(income["isentos"])
        if apuration["exempt_gain_total"] > ZERO:
            code = rules.exempt_stock_gain_code
            isentos.append(
                {
                    "ficha": code.ficha,
                    "code": code.code,
                    "description": code.description,
                    "symbol": "",
                    "name": "Total do ano",
                    "payer_cnpj": "",
                    "amount": _s(apuration["exempt_gain_total"]),
                }
            )
        isentos.sort(key=lambda row: (row["code"], row["symbol"]))

        missing_cnpj = sorted(
            {a.symbol for a in self.assets.values() if not a.cnpj}
        )
        warnings = list(self.warnings)
        if missing_cnpj:
            warnings.append(
                "CNPJ ausente para: " + ", ".join(missing_cnpj) + "."
            )

        def carry(d):
            return {k: _s(v) for k, v in sorted(d.items())}

        darf_total = sum(
            (Decimal(row["darf_amount"]) for row in apuration["darf"]), ZERO
        )
        return {
            "meta": {
                "report_type": "irpf",
                "tax_year": self.year,
                "currency": "BRL",
                "codes_verified_against": rules.codes_verified_against,
                "disclaimer": r.DISCLAIMER,
                "warnings": warnings,
            },
            "bens_e_direitos": self._bens(),
            "rendimentos_isentos": isentos,
            "tributacao_exclusiva": income["exclusiva"],
            "renda_variavel_mensal": apuration["monthly"],
            "darf": apuration["darf"],
            "dividend_withholding": income["withholding"],
            "totals": {
                "dividends": _s(income["dividends_total"]),
                "exempt_stock_gains": _s(apuration["exempt_gain_total"]),
                "darf_total": _s(darf_total),
                "darf_pending_below_minimum": _s(apuration["darf_pending"]),
                "irrf_not_offset": _s(apuration["irrf_leftover"]),
                "loss_carry_opening": carry(apuration["carry_opening"]),
                "loss_carry_closing": carry(apuration["carry_closing"]),
            },
        }


def compute_irpf(
    year: int,
    assets: dict[str, AssetInfo],
    trades: list[Trade],
    incomes: list[IncomeEvent] | None = None,
) -> dict:
    """Convenience wrapper around :class:`IrpfEngine`."""
    return IrpfEngine(year, assets, trades, incomes or []).run()
