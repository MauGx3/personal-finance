"""Tesouro Direto bond prices, from the Treasury's public price history.

The National Treasury publishes one CSV with the daily price of every Tesouro
Direto bond since 2002 (dataset "Taxas dos Títulos Ofertados pelo Tesouro
Direto" on Tesouro Transparente, ODbL licence). It needs no key.

Columns: ``Tipo Titulo;Data Vencimento;Data Base;Taxa Compra Manha;
Taxa Venda Manha;PU Compra Manha;PU Venda Manha;PU Base Manha``, with ``;`` as
separator, decimal commas and day-first dates.

An asset on the ``TESOURO`` exchange names its bond with a family code and the
maturity: ``IPCA2035`` or, where a family has two bonds maturing in the same
year, ``IPCA20350515``. The price stored is the morning sell-back price
("PU Venda Manhã"), what the Treasury pays an investor who sells that day,
falling back to the base price when no sell-back price was published.
"""

from __future__ import annotations

import csv
import io
import logging
import re
import unicodedata
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from django.conf import settings

from apps.core.money import ZERO, parse_date, parse_decimal

from ..base import DailyClose, PriceProvider, ProviderError, SymbolInfo, SymbolNotFound

logger = logging.getLogger(__name__)

# Ticker family code -> normalized "Tipo Titulo" name in the Treasury's file.
FAMILIES = {
    "SELIC": "tesouroselic",
    "PRE": "tesouroprefixado",
    "PREJ": "tesouroprefixadocomjurossemestrais",
    "IPCA": "tesouroipca",
    "IPCAJ": "tesouroipcacomjurossemestrais",
    "IGPMJ": "tesouroigpmcomjurossemestrais",
    "RENDA": "tesourorendaaposentadoriaextra",
    "EDUCA": "tesouroeduca",
}
FAMILY_NAMES = {
    "SELIC": "Tesouro Selic",
    "PRE": "Tesouro Prefixado",
    "PREJ": "Tesouro Prefixado com Juros Semestrais",
    "IPCA": "Tesouro IPCA+",
    "IPCAJ": "Tesouro IPCA+ com Juros Semestrais",
    "IGPMJ": "Tesouro IGPM+ com Juros Semestrais",
    "RENDA": "Tesouro Renda+ Aposentadoria Extra",
    "EDUCA": "Tesouro Educa+",
}

_TICKER = re.compile(r"^(?P<family>[A-Z]+?)(?P<year>\d{4})(?P<monthday>\d{4})?$")
_TIMEOUT_SECONDS = 60


def normalize_title(text: str) -> str:
    """``"Tesouro IPCA+ com Juros Semestrais"`` -> ``"tesouroipcacomjurossemestrais"``."""
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", plain.lower())


@dataclass(frozen=True)
class BondSymbol:
    family: str
    year: int
    maturity: date | None  # set when the ticker gives the full date


def parse_symbol(symbol: str) -> BondSymbol:
    """Read ``IPCA2035`` or ``IPCA20350515``.

    Raises:
        SymbolNotFound: if the symbol does not follow the convention.
    """
    match = _TICKER.match((symbol or "").strip().upper())
    if not match or match["family"] not in FAMILIES:
        codes = ", ".join(FAMILIES)
        raise SymbolNotFound(
            f"{symbol!r} is not a Tesouro Direto ticker. Use a family code ({codes}) "
            "followed by the maturity year, e.g. IPCA2035, or the full date, e.g. IPCA20350515."
        )
    year = int(match["year"])
    maturity = None
    if match["monthday"]:
        try:
            maturity = date(year, int(match["monthday"][:2]), int(match["monthday"][2:]))
        except ValueError as exc:
            raise SymbolNotFound(f"{symbol!r} has an invalid maturity date.") from exc
    return BondSymbol(match["family"], year, maturity)


def parse_prices(text: str) -> dict[tuple[str, date], list[DailyClose]]:
    """Parse the Treasury CSV into closes per (normalized title, maturity), oldest first.

    Rows that cannot be read are skipped with a warning; a file without the
    expected columns raises :class:`ProviderError`.
    """
    reader = csv.DictReader(io.StringIO(text), delimiter=";")
    needed = {"Tipo Titulo", "Data Vencimento", "Data Base", "PU Venda Manha", "PU Base Manha"}
    if not reader.fieldnames or not needed <= {name.strip() for name in reader.fieldnames}:
        raise ProviderError("The Tesouro Direto price file does not have the expected columns.")

    series: dict[tuple[str, date], dict[date, DailyClose]] = {}
    for row in reader:
        row = {(key or "").strip(): (value or "").strip() for key, value in row.items()}
        try:
            title = normalize_title(row["Tipo Titulo"])
            maturity = parse_date(row["Data Vencimento"])
            day = parse_date(row["Data Base"])
            price = parse_decimal(row["PU Venda Manha"])
            if price <= ZERO:
                price = parse_decimal(row["PU Base Manha"])
        except ValueError:
            logger.warning("Skipping unreadable Tesouro Direto row: %s", row)
            continue
        if price > ZERO:
            series.setdefault((title, maturity), {})[day] = DailyClose(day, price)
    return {key: sorted(days.values(), key=lambda c: c.day) for key, days in series.items()}


def _download(url: str) -> bytes:
    # Only https: urllib would also open file:// and other local schemes.
    if urllib.parse.urlsplit(url).scheme != "https":
        raise ValueError(f"TESOURO_PRICES_URL must be an https address, got {url!r}.")
    request = urllib.request.Request(url, headers={"User-Agent": "personal-finance"})
    with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:  # nosec B310
        return response.read()


def _decode(payload: bytes) -> str:
    try:
        return payload.decode("utf-8-sig")
    except UnicodeDecodeError:
        return payload.decode("latin-1")


class TesouroDiretoProvider(PriceProvider):
    """Prices for assets on the ``TESOURO`` exchange.

    The whole history is one file, so it is downloaded once per provider
    instance (one sync run) and every bond is read from it.
    """

    name = "tesouro"

    def __init__(self, fetch: Callable[[str], bytes] | None = None) -> None:
        self._fetch = fetch or _download
        self._series: dict[tuple[str, date], list[DailyClose]] | None = None

    def _all_series(self) -> dict[tuple[str, date], list[DailyClose]]:
        if self._series is None:
            url = settings.TESOURO_PRICES_URL
            try:
                payload = self._fetch(url)
            except (OSError, ValueError) as exc:  # network errors, timeouts, a bad URL
                raise ProviderError(f"Could not download Tesouro Direto prices: {exc}") from exc
            self._series = parse_prices(_decode(payload))
        return self._series

    def _series_for(self, symbol: str) -> list[DailyClose]:
        bond = parse_symbol(symbol)
        title = FAMILIES[bond.family]
        maturities = [
            maturity
            for (series_title, maturity) in self._all_series()
            if series_title == title
            and (maturity == bond.maturity if bond.maturity else maturity.year == bond.year)
        ]
        if not maturities:
            raise SymbolNotFound(f"No Tesouro Direto prices for {symbol}.")
        if len(maturities) > 1:
            dates = ", ".join(m.strftime("%Y%m%d") for m in sorted(maturities))
            raise SymbolNotFound(
                f"{symbol} matches more than one bond (maturities {dates}); "
                f"use the full date, e.g. {bond.family}{min(maturities):%Y%m%d}."
            )
        return self._all_series()[(title, maturities[0])]

    def daily_closes(self, symbol: str, start: date, end: date) -> list[DailyClose]:
        return [c for c in self._series_for(symbol) if start <= c.day <= end]

    def fx_symbol(self, base: str, quote: str) -> str:
        raise ProviderError("The Tesouro Direto provider has no exchange rates.")

    def info(self, symbol: str) -> SymbolInfo:
        bond = parse_symbol(symbol)
        maturity = bond.maturity or bond.year
        return SymbolInfo(
            name=f"{FAMILY_NAMES[bond.family]} {maturity}",
            currency="BRL",
            quote_type="Tesouro Direto",
        )
