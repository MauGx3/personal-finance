"""Tests for the Brazilian IRPF engine, with hand-computed expectations.

All figures are worked out by hand in the comments next to each case.
"""

from datetime import date
from decimal import Decimal as D

import pytest

from personal_finance.tax.irpf_engine import (
    AssetInfo,
    IncomeEvent,
    Trade,
    compute_irpf,
)
from personal_finance.tax.irpf_rules import darf_due_date, rules_for

pytestmark = [pytest.mark.tax, pytest.mark.financial]

ASSETS = {
    "PETR4": AssetInfo("PETR4", "PETR4", "Petrobras PN", "acao", "1"),
    "VALE3": AssetInfo("VALE3", "VALE3", "Vale ON", "acao", "2"),
    "ITUB4": AssetInfo("ITUB4", "ITUB4", "Itaú PN", "acao", "3"),
    "BBAS3": AssetInfo("BBAS3", "BBAS3", "Banco do Brasil", "acao", "4"),
    "BOVA11": AssetInfo("BOVA11", "BOVA11", "iShares Ibovespa", "etf", "5"),
    "HGLG11": AssetInfo("HGLG11", "HGLG11", "CSHG Logística", "fii", "6"),
}


def buy(day, key, qty, price, fees="0", broker="XP"):
    return Trade(day, key, broker, "buy", D(qty), D(price), D(fees))


def sell(day, key, qty, price, fees="0", broker="XP"):
    return Trade(day, key, broker, "sell", D(qty), D(price), D(fees))


def rows(payload, category=None):
    return [
        row
        for row in payload["renda_variavel_mensal"]
        if category is None or row["category"] == category
    ]


def month_row(payload, month, category):
    matches = [
        row
        for row in payload["renda_variavel_mensal"]
        if row["month"] == month and row["category"] == category
    ]
    assert len(matches) == 1, matches
    return matches[0]


def darf_row(payload, month):
    matches = [row for row in payload["darf"] if row["month"] == month]
    assert len(matches) == 1, matches
    return matches[0]


def bens(payload, symbol):
    return next(r for r in payload["bens_e_direitos"] if r["symbol"] == symbol)


def isento(payload, code):
    return [r for r in payload["rendimentos_isentos"] if r["code"] == code]


class TestAverageCost:
    def test_average_cost_includes_fees_and_survives_partial_sale(self):
        # 2025: 100 @ 10 + 2 fee -> cost 1002.
        # 2026: +50 @ 20 -> cost 2002 for 150.
        # Sell 50 @ 30: basis 2002 * 50/150 = 667.33; left 1334.67 / 100.
        trades = [
            buy(date(2025, 3, 3), "PETR4", "100", "10", "2"),
            buy(date(2026, 2, 2), "PETR4", "50", "20"),
            sell(date(2026, 5, 4), "PETR4", "50", "30"),
        ]
        payload = compute_irpf(2026, ASSETS, trades)
        row = bens(payload, "PETR4")
        assert row["code"] == "03-01"
        assert row["quantity_previous"] == "100"
        assert row["cost_previous"] == "1002.00"
        assert row["quantity_current"] == "100"
        assert row["cost_current"] == "1334.67"
        assert row["average_cost_current"] == "13.35"
        # Gain 1500 - 667.33 = 832.67, exempt (sales 1500 <= 20k).
        assert isento(payload, "20")[0]["amount"] == "832.67"

    def test_positions_are_reported_at_cost_not_market_value(self):
        trades = [buy(date(2026, 1, 5), "VALE3", "10", "70", "1")]
        row = bens(compute_irpf(2026, ASSETS, trades), "VALE3")
        assert row["cost_current"] == "701.00"
        assert row["quantity_previous"] == "0"
        assert "Custo médio R$ 70,10" in row["discriminacao"]

    def test_split_adds_shares_without_changing_total_cost(self):
        trades = [
            buy(date(2026, 1, 5), "ITUB4", "100", "30"),
            Trade(date(2026, 2, 1), "ITUB4", "XP", "split", D("100")),
        ]
        row = bens(compute_irpf(2026, ASSETS, trades), "ITUB4")
        assert row["quantity_current"] == "200"
        assert row["cost_current"] == "3000.00"
        assert row["average_cost_current"] == "15.00"


class TestExemption:
    def test_sales_of_exactly_20000_are_exempt(self):
        # 1000 @ 10 bought; sold 1000 @ 20 -> sales 20000.00, gain 10000.
        trades = [
            buy(date(2026, 1, 5), "PETR4", "1000", "10"),
            sell(date(2026, 2, 10), "PETR4", "1000", "20"),
        ]
        payload = compute_irpf(2026, ASSETS, trades)
        row = month_row(payload, "2026-02", "common")
        assert row["exempt_month"] is True
        assert row["exempt_stock_gain"] == "10000.00"
        assert row["tax"] == "0.00"
        assert isento(payload, "20")[0]["amount"] == "10000.00"
        assert payload["totals"]["darf_total"] == "0.00"

    def test_sales_above_20000_tax_the_whole_gain(self):
        # Sold 1000 @ 20.01 -> sales 20010, gain 10010, tax 15% = 1501.50.
        # IRRF 0,005% of 20010 = 1.00 -> waived (<= R$ 1).
        trades = [
            buy(date(2026, 1, 5), "PETR4", "1000", "10"),
            sell(date(2026, 2, 10), "PETR4", "1000", "20.01"),
        ]
        payload = compute_irpf(2026, ASSETS, trades)
        row = month_row(payload, "2026-02", "common")
        assert row["exempt_month"] is False
        assert row["taxable_base"] == "10010.00"
        assert row["tax"] == "1501.50"
        darf = darf_row(payload, "2026-02")
        assert darf["irrf_offset"] == "0.00"
        assert darf["darf_amount"] == "1501.50"
        assert darf["darf_code"] == "6015"
        assert darf["due_date"] == "2026-03-31"
        assert isento(payload, "20") == []

    def test_exemption_sums_sales_across_brokers(self):
        # 15000 at XP + 15000 at RICO = 30000 > 20000 -> taxed.
        # Gain 2 x 5000 = 10000, tax 1500. IRRF 0.75 per broker: waived.
        trades = [
            buy(date(2026, 1, 2), "PETR4", "1000", "10", broker="XP"),
            buy(date(2026, 1, 2), "PETR4", "1000", "10", broker="RICO"),
            sell(date(2026, 2, 10), "PETR4", "1000", "15", broker="XP"),
            sell(date(2026, 2, 10), "PETR4", "1000", "15", broker="RICO"),
        ]
        payload = compute_irpf(2026, ASSETS, trades)
        row = month_row(payload, "2026-02", "common")
        assert row["stock_sales"] == "30000.00"
        assert row["tax"] == "1500.00"
        assert darf_row(payload, "2026-02")["darf_amount"] == "1500.00"

    def test_etf_gains_never_get_the_exemption(self):
        # BOVA11: 10 @ 100 -> sold @ 120: gain 200, sales 1200, tax 30.
        trades = [
            buy(date(2026, 1, 5), "BOVA11", "10", "100"),
            sell(date(2026, 2, 5), "BOVA11", "10", "120"),
        ]
        payload = compute_irpf(2026, ASSETS, trades)
        row = month_row(payload, "2026-02", "common")
        assert row["result"] == "200.00"
        assert row["tax"] == "30.00"

    def test_stock_loss_in_exempt_month_is_still_carried(self):
        # Sold 100 VALE3 bought @ 100 for 50: loss 5000 in an exempt month.
        trades = [
            buy(date(2026, 1, 5), "VALE3", "100", "100"),
            sell(date(2026, 1, 20), "VALE3", "100", "50"),
        ]
        payload = compute_irpf(2026, ASSETS, trades)
        row = month_row(payload, "2026-01", "common")
        assert row["result"] == "-5000.00"
        assert row["loss_carry_end"] == "5000.00"
        assert payload["totals"]["loss_carry_closing"]["common"] == "5000.00"


class TestDayTrade:
    def test_day_trade_taxed_at_20_percent_with_irrf_offset(self):
        # Buy 100 @ 10 + 1, sell 100 @ 12 - 1, same day and broker.
        # Result = 1199 - 1001 = 198; tax 39.60; IRRF 1% = 1.98 -> DARF 37.62.
        trades = [
            buy(date(2026, 3, 3), "PETR4", "100", "10", "1"),
            sell(date(2026, 3, 3), "PETR4", "100", "12", "1"),
        ]
        payload = compute_irpf(2026, ASSETS, trades)
        row = month_row(payload, "2026-03", "day_trade")
        assert row["result"] == "198.00"
        assert row["tax"] == "39.60"
        darf = darf_row(payload, "2026-03")
        assert darf["irrf_withheld_estimate"] == "1.98"
        assert darf["irrf_offset"] == "1.98"
        assert darf["darf_amount"] == "37.62"
        # Day trades never touch the position.
        assert payload["bens_e_direitos"] == []
        assert rows(payload, "common") == []

    def test_only_the_matched_quantity_is_day_trade(self):
        # Hold 100 @ 10. Same day: buy 50 @ 20, sell 80 @ 21.
        # Day trade: 50 x (21 - 20) = 50. Common: 30 sold at avg cost 10:
        # 30 x (21 - 10) = 330, exempt. Position left: 70 @ 10 = 700.
        trades = [
            buy(date(2026, 1, 5), "PETR4", "100", "10"),
            buy(date(2026, 2, 3), "PETR4", "50", "20"),
            sell(date(2026, 2, 3), "PETR4", "80", "21"),
        ]
        payload = compute_irpf(2026, ASSETS, trades)
        assert month_row(payload, "2026-02", "day_trade")["result"] == "50.00"
        common = month_row(payload, "2026-02", "common")
        assert common["exempt_stock_gain"] == "330.00"
        assert bens(payload, "PETR4")["cost_current"] == "700.00"

    def test_buy_and_sell_at_different_brokers_is_not_day_trade(self):
        trades = [
            buy(date(2026, 1, 5), "PETR4", "100", "10", broker="XP"),
            buy(date(2026, 2, 3), "PETR4", "100", "10", broker="XP"),
            sell(date(2026, 2, 3), "PETR4", "100", "12", broker="RICO"),
        ]
        payload = compute_irpf(2026, ASSETS, trades)
        assert rows(payload, "day_trade") == []
        common = month_row(payload, "2026-02", "common")
        assert common["exempt_stock_gain"] == "200.00"

    def test_common_losses_do_not_offset_day_trade_gains(self):
        # Jan: common loss 5000. Feb: day-trade gain 100 -> tax 20.00
        # (IRRF 1.00 is waived). Mar: common gain 10000 on 30000 sales,
        # minus 5000 carried -> base 5000, tax 750, IRRF 1.50 -> 748.50.
        trades = [
            buy(date(2026, 1, 5), "VALE3", "100", "100"),
            sell(date(2026, 1, 20), "VALE3", "100", "50"),
            buy(date(2026, 2, 10), "ITUB4", "10", "30"),
            sell(date(2026, 2, 10), "ITUB4", "10", "40"),
            buy(date(2026, 3, 2), "BBAS3", "1000", "20"),
            sell(date(2026, 3, 20), "BBAS3", "1000", "30"),
        ]
        payload = compute_irpf(2026, ASSETS, trades)
        dt = month_row(payload, "2026-02", "day_trade")
        assert dt["loss_compensated"] == "0.00"
        assert dt["tax"] == "20.00"
        assert darf_row(payload, "2026-02")["darf_amount"] == "20.00"
        march = month_row(payload, "2026-03", "common")
        assert march["loss_carry_start"] == "5000.00"
        assert march["loss_compensated"] == "5000.00"
        assert march["taxable_base"] == "5000.00"
        assert march["tax"] == "750.00"
        darf = darf_row(payload, "2026-03")
        assert darf["irrf_offset"] == "1.50"
        assert darf["darf_amount"] == "748.50"


class TestFiiAndDarf:
    def test_fii_gain_taxed_at_20_percent_without_exemption(self):
        # 100 @ 100 -> sold @ 110: gain 1000 on 11000 sales; tax 200.
        trades = [
            buy(date(2026, 1, 5), "HGLG11", "100", "100"),
            sell(date(2026, 2, 5), "HGLG11", "100", "110"),
        ]
        payload = compute_irpf(2026, ASSETS, trades)
        row = month_row(payload, "2026-02", "fii")
        assert row["tax"] == "200.00"
        assert rows(payload, "common") == []
        assert darf_row(payload, "2026-02")["darf_amount"] == "200.00"

    def test_darf_under_10_rolls_into_next_month(self):
        # Apr: FII gain 40 -> tax 8.00 (< 10, carried).
        # May: FII gain 15 -> tax 3.00; 3 + 8 = 11.00 -> DARF.
        trades = [
            buy(date(2026, 4, 1), "HGLG11", "10", "100"),
            sell(date(2026, 4, 20), "HGLG11", "10", "104"),
            buy(date(2026, 5, 4), "HGLG11", "10", "100"),
            sell(date(2026, 5, 20), "HGLG11", "10", "101.50"),
        ]
        payload = compute_irpf(2026, ASSETS, trades)
        april = darf_row(payload, "2026-04")
        assert april["darf_amount"] == "0.00"
        assert april["carried_to_next"] == "8.00"
        assert april["due_date"] == ""
        may = darf_row(payload, "2026-05")
        assert may["carried_from_previous"] == "8.00"
        assert may["darf_amount"] == "11.00"
        assert may["due_date"] == "2026-06-30"


class TestIncome:
    def test_dividend_withholding_applies_to_whole_amount_over_50000(self):
        incomes = [
            IncomeEvent(date(2026, 3, 5), "PETR4", "dividend", D("50000")),
            IncomeEvent(date(2026, 4, 5), "PETR4", "dividend", D("50000.01")),
        ]
        payload = compute_irpf(2026, ASSETS, [], incomes)
        flagged = payload["dividend_withholding"]
        assert [row["month"] for row in flagged] == ["2026-04"]
        assert flagged[0]["expected_irrf"] == "5000.00"
        assert isento(payload, "09")[0]["amount"] == "100000.01"

    def test_no_dividend_withholding_before_2026(self):
        incomes = [
            IncomeEvent(date(2025, 4, 5), "PETR4", "dividend", D("60000")),
        ]
        payload = compute_irpf(2025, ASSETS, [], incomes)
        assert payload["dividend_withholding"] == []

    def test_jcp_goes_to_exclusive_taxation_net_of_irrf(self):
        incomes = [
            IncomeEvent(date(2026, 6, 1), "ITUB4", "jcp", D("1000"), D("150")),
            IncomeEvent(date(2026, 7, 1), "BBAS3", "jcp", D("200")),
        ]
        payload = compute_irpf(2026, ASSETS, [], incomes)
        by_symbol = {
            row["symbol"]: row for row in payload["tributacao_exclusiva"]
        }
        assert by_symbol["ITUB4"]["code"] == "10"
        assert by_symbol["ITUB4"]["net"] == "850.00"
        assert by_symbol["ITUB4"]["irrf_is_estimate"] is False
        assert by_symbol["BBAS3"]["irrf"] == "30.00"
        assert by_symbol["BBAS3"]["irrf_is_estimate"] is True

    def test_fii_income_is_exempt(self):
        incomes = [
            IncomeEvent(date(2026, 6, 1), "HGLG11", "fii_income", D("80"))
        ]
        payload = compute_irpf(2026, ASSETS, [], incomes)
        assert payload["rendimentos_isentos"][0]["code"] == "26"


class TestGuards:
    def test_selling_more_than_held_warns(self):
        trades = [sell(date(2026, 2, 5), "PETR4", "10", "30")]
        payload = compute_irpf(2026, ASSETS, trades)
        assert any("sem posição" in w for w in payload["meta"]["warnings"])

    def test_unverified_year_is_refused(self):
        with pytest.raises(ValueError):
            rules_for(2027)
        with pytest.raises(ValueError):
            compute_irpf(2027, ASSETS, [])

    def test_unknown_asset_is_refused(self):
        with pytest.raises(ValueError):
            compute_irpf(
                2026, ASSETS, [buy(date(2026, 1, 2), "XXXX3", "1", "1")]
            )

    def test_payload_is_deterministic(self):
        trades = [
            buy(date(2026, 1, 5), "PETR4", "1000", "10"),
            sell(date(2026, 2, 10), "PETR4", "1000", "20.01"),
        ]
        assert compute_irpf(2026, ASSETS, trades) == compute_irpf(
            2026, ASSETS, list(reversed(trades))
        )


@pytest.mark.parametrize(
    ("year", "month", "expected"),
    [
        (2026, 1, date(2026, 2, 27)),  # 28 Feb 2026 is a Saturday
        (2026, 2, date(2026, 3, 31)),
        (2024, 2, date(2024, 3, 28)),  # 29 Mar 2024 was Good Friday
        (2026, 11, date(2026, 12, 30)),  # 31 Dec has no banking
        (2026, 12, date(2027, 1, 29)),  # 31 Jan 2027 is a Sunday
    ],
)
def test_darf_due_date(year, month, expected):
    assert darf_due_date(year, month) == expected
