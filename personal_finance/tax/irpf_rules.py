"""Brazilian IRPF parameters, versioned by calendar (tax) year.

Every rate, threshold and DIRPF code used by the IRPF export lives here, so
a new filing year is a data change plus a test update.

Verification status (checked 2026-12-06):

* Rates, the R$ 20.000 monthly exemption, DARF code 6015 and its deadline:
  unchanged for 2026 because MP 1.303/2025, which would have replaced them,
  lapsed in October 2025 without a vote.
* Dividend withholding: Lei nº 15.270/2025 (art. 6º-A of Lei nº
  9.249/1995) withholds 10% on the *whole* monthly amount a single payer
  distributes to an individual once it exceeds R$ 50.000, from 1 Jan 2026.
* DIRPF ficha codes: taken from the DIRPF 2026 layout (ano-calendário
  2025). The PGD for ano-calendário 2026 (DIRPF 2027) is only released
  around March 2027, so ``codes_verified_against`` must be re-checked then.

This module has no Django dependency on purpose.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

# Categories of a sale for monthly apuration.
CATEGORY_COMMON = "common"  # Operações comuns (stocks, ETFs, BDRs)
CATEGORY_DAY_TRADE = "day_trade"
CATEGORY_FII = "fii"  # Operações em FII / Fiagro

# Asset classes understood by the engine.
ASSET_STOCK = "acao"  # Ações à vista: the only class with the exemption
ASSET_ETF = "etf"
ASSET_BDR = "bdr"
ASSET_FII = "fii"
ASSET_FIXED_INCOME = "renda_fixa"

ASSET_CLASSES = (
    ASSET_STOCK,
    ASSET_ETF,
    ASSET_BDR,
    ASSET_FII,
    ASSET_FIXED_INCOME,
)

# Income kinds.
INCOME_DIVIDEND = "dividend"
INCOME_JCP = "jcp"
INCOME_FII = "fii_income"


@dataclass(frozen=True)
class FichaCode:
    """A DIRPF ficha (form section) and its code."""

    ficha: str
    code: str
    description: str


@dataclass(frozen=True)
class IrpfRules:
    """Parameters for one calendar year of Brazilian income."""

    year: int
    common_rate: Decimal
    day_trade_rate: Decimal
    fii_rate: Decimal
    stock_exemption_monthly_sales: Decimal
    darf_code: str
    darf_minimum: Decimal
    irrf_common_rate: Decimal  # "dedo-duro" on sale value
    irrf_day_trade_rate: Decimal  # on positive day-trade result
    irrf_minimum: Decimal  # withholding up to this amount is waived
    jcp_rate: Decimal
    dividend_withholding_threshold: Decimal | None
    dividend_withholding_rate: Decimal | None
    codes_verified_against: str
    bens_codes: dict[str, FichaCode] = field(default_factory=dict)
    income_codes: dict[str, FichaCode] = field(default_factory=dict)
    exempt_stock_gain_code: FichaCode | None = None


_BENS = {
    ASSET_STOCK: FichaCode("Bens e Direitos", "03-01", "Ações"),
    ASSET_FII: FichaCode(
        "Bens e Direitos", "07-03", "Fundos de Investimento Imobiliário"
    ),
    # ETF: guides disagree on the code (07-06 vs 07-09); left for the user.
    ASSET_ETF: FichaCode("Bens e Direitos", "07-??", "ETF - verificar"),
    ASSET_BDR: FichaCode("Bens e Direitos", "04-04", "BDR - verificar"),
    ASSET_FIXED_INCOME: FichaCode(
        "Bens e Direitos", "04-02", "Títulos públicos e privados"
    ),
}

_INCOME = {
    INCOME_DIVIDEND: FichaCode(
        "Rendimentos Isentos e Não Tributáveis",
        "09",
        "Lucros e dividendos recebidos",
    ),
    INCOME_FII: FichaCode(
        "Rendimentos Isentos e Não Tributáveis",
        "26",
        "Rendimentos de FII - verificar",
    ),
    INCOME_JCP: FichaCode(
        "Rendimentos Sujeitos à Tributação Exclusiva/Definitiva",
        "10",
        "Juros sobre capital próprio (valor líquido)",
    ),
}

_EXEMPT_STOCK_GAIN = FichaCode(
    "Rendimentos Isentos e Não Tributáveis",
    "20",
    "Ganhos líquidos em ações com vendas até R$ 20.000/mês",
)


def _rules(year: int, *, dividend_withholding: bool) -> IrpfRules:
    return IrpfRules(
        year=year,
        common_rate=Decimal("0.15"),
        day_trade_rate=Decimal("0.20"),
        fii_rate=Decimal("0.20"),
        stock_exemption_monthly_sales=Decimal("20000.00"),
        darf_code="6015",
        darf_minimum=Decimal("10.00"),
        irrf_common_rate=Decimal("0.00005"),
        irrf_day_trade_rate=Decimal("0.01"),
        irrf_minimum=Decimal("1.00"),
        jcp_rate=Decimal("0.15"),
        dividend_withholding_threshold=(
            Decimal("50000.00") if dividend_withholding else None
        ),
        dividend_withholding_rate=(
            Decimal("0.10") if dividend_withholding else None
        ),
        codes_verified_against="DIRPF 2026 (ano-calendário 2025)",
        bens_codes=_BENS,
        income_codes=_INCOME,
        exempt_stock_gain_code=_EXEMPT_STOCK_GAIN,
    )


# Years earlier than 2025 reuse the 2025 parameters; they are needed only to
# rebuild average cost and carried-forward losses, not for filing.
RULES_BY_YEAR: dict[int, IrpfRules] = {
    2025: _rules(2025, dividend_withholding=False),
    2026: _rules(2026, dividend_withholding=True),
}

SUPPORTED_FILING_YEARS = (2026,)


def rules_for(year: int) -> IrpfRules:
    """Return the parameters for a calendar year.

    Raises:
        ValueError: if the year is later than the newest verified year.
    """
    if year in RULES_BY_YEAR:
        return RULES_BY_YEAR[year]
    newest = max(RULES_BY_YEAR)
    if year > newest:
        raise ValueError(
            f"IRPF rules for {year} have not been verified; add them to "
            "personal_finance/tax/irpf_rules.py first."
        )
    return RULES_BY_YEAR[min(RULES_BY_YEAR)]


# --------------------------------------------------------------------------
# DARF due dates: last business day of the month after the gain.
# --------------------------------------------------------------------------


def _easter(year: int) -> date:
    """Gregorian Easter Sunday (anonymous algorithm)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l_ = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l_) // 451
    month, day = divmod(h + l_ - 7 * m + 114, 31)
    return date(year, month, day + 1)


def bank_holidays(year: int) -> set[date]:
    """National days without banking in Brazil (no state/city holidays)."""
    easter = _easter(year)
    fixed = [
        (1, 1),
        (4, 21),
        (5, 1),
        (9, 7),
        (10, 12),
        (11, 2),
        (11, 15),
        (11, 20),
        (12, 25),
        (12, 31),  # no public banking on 31 December
    ]
    days = {date(year, m, d) for m, d in fixed}
    days |= {
        easter - timedelta(days=48),  # Carnival Monday
        easter - timedelta(days=47),  # Carnival Tuesday
        easter - timedelta(days=2),  # Good Friday
        easter + timedelta(days=60),  # Corpus Christi
    }
    return days


def darf_due_date(year: int, month: int) -> date:
    """Due date of the DARF for gains in ``year``/``month``."""
    if month == 12:
        due_year, due_month = year + 1, 1
    else:
        due_year, due_month = year, month + 1
    if due_month == 12:
        candidate = date(due_year, 12, 31)
    else:
        candidate = date(due_year, due_month + 1, 1) - timedelta(days=1)
    holidays = bank_holidays(due_year)
    while candidate.weekday() >= 5 or candidate in holidays:
        candidate -= timedelta(days=1)
    return candidate


DISCLAIMER = (
    "Relatório auxiliar, não é a declaração. Confira cada valor com os "
    "informes de rendimentos e as notas de corretagem, e com as regras da "
    "Receita Federal para o ano. Em caso de dúvida, consulte um contador."
)
