"""Tesouro Direto adapter: brapi.dev first, official Tesouro Transparente CSV second.

Bonds are identified by brapi's bond code ("slug"), e.g.
``tesouro-selic-01032031`` (name + maturity as DDMMYYYY). The slug is stored on
the asset as ``external_id`` so a bond survives renames of its display name.

Valuation rule (see docs/spikes/brazilian-market-data-providers-spike.md):
a held bond is worth its ``sellPrice`` (what the Treasury pays on early
redemption), falling back to ``basePrice``. ``buyPrice`` is never used to value
a holding. Buy and sell *rates* are kept as returned, with ``rate_type``
saying what they measure, because their meaning changes by indexer (spread
over Selic, nominal rate, real rate over IPCA/IGP-M).

Prices change once per business day. The official CSV is a ~14 MiB file with
the full history since 2002, so it is only downloaded when brapi fails, and it
is parsed once per ``TESOURO_CACHE_SECONDS`` per adapter instance.
"""

from __future__ import annotations

import csv
import io
import re
import time
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

import requests

try:
    from loguru import logger
except ImportError:  # pragma: no cover
    import logging

    logger = logging.getLogger(__name__)

from .adapter import (
    BaseDataSourceAdapter,
    DataSourceError,
    InvalidSymbolError,
    RateLimitError,
)
from .brapi_adapter import BrapiClient, _chunks, _decimal, _setting
from .types import (
    CompanyInfo,
    HistoricalPricePoint,
    HistoricalSeries,
    PricePoint,
)

SAO_PAULO = ZoneInfo("America/Sao_Paulo")
MAX_BONDS_PER_REQUEST = 20  # documented limit of /api/v2/treasury/indicators
SOURCE_BRAPI = "brapi"
SOURCE_CSV = "tesouro_transparente"
DEFAULT_CSV_URL = (
    "https://www.tesourotransparente.gov.br/ckan/dataset/"
    "df56aa42-484a-4a59-8184-7676580c81e3/resource/"
    "796d2059-14e9-44e3-80c9-2d9e30b405c1/download/precotaxatesourodireto.csv"
)

_SLUG_RE = re.compile(r"^tesouro-([a-z0-9-]+)-(\d{2})(\d{2})(\d{4})$")
# Words that do not distinguish one bond family from another.
_FAMILY_STOPWORDS = {"tesouro", "com", "de", "aposentadoria", "extra"}

_INDEXER_FROM_BRAPI = {
    "selic": "SELIC",
    "ipca": "IPCA",
    "prefixado": "PREFIXADO",
    "igpm": "IGPM",
}

# Days of history requested for each period accepted by the adapter interface.
_PERIOD_DAYS = {
    "1d": 1,
    "5d": 5,
    "7d": 7,
    "1mo": 31,
    "3mo": 92,
    "6mo": 183,
    "1y": 366,
    "2y": 731,
    "5y": 1827,
    "10y": 3653,
}
_FIRST_CSV_DATE = date(2002, 1, 1)


# -- bond identity --------------------------------------------------------


def _tokens(text: str) -> frozenset[str]:
    ascii_text = (
        unicodedata.normalize("NFKD", text)
        .encode("ascii", "ignore")
        .decode("ascii")
    )
    words = re.split(r"[^a-z0-9]+", ascii_text.lower().replace("+", " "))
    return frozenset(w for w in words if w and w not in _FAMILY_STOPWORDS)


def bond_family(bond_type: str) -> frozenset[str]:
    """Family key for a bond name, e.g. 'Tesouro IPCA+ com Juros Semestrais'."""
    return _tokens(bond_type)


def parse_tesouro_slug(slug: str) -> tuple[frozenset[str], date]:
    """Split a bond code into (family key, maturity date).

    Raises InvalidSymbolError when the code is malformed.
    """
    match = (
        _SLUG_RE.match(slug.strip().lower()) if isinstance(slug, str) else None
    )
    if not match:
        raise InvalidSymbolError(
            f"Not a Tesouro Direto bond code: {str(slug)[:40]}"
        )
    name, day, month, year = match.groups()
    try:
        maturity = date(int(year), int(month), int(day))
    except ValueError:
        raise InvalidSymbolError(
            f"Invalid maturity in bond code: {slug[:40]}"
        ) from None
    return _tokens(name), maturity


def is_tesouro_slug(symbol: Any) -> bool:
    try:
        parse_tesouro_slug(symbol)
    except InvalidSymbolError:
        return False
    return True


def _indexer_for_family(family: frozenset[str]) -> str:
    if "selic" in family:
        return "SELIC"
    if "igpm" in family:
        return "IGPM"
    if "prefixado" in family:
        return "PREFIXADO"
    # IPCA+, Renda+ and Educa+ are all IPCA-indexed.
    return "IPCA"


# -- quotes ---------------------------------------------------------------


@dataclass
class TesouroBondQuote:
    """One bond's indicative rates and unit prices on ``base_date`` (BRL)."""

    slug: str
    bond_type: str
    maturity_date: date
    base_date: date
    indexer: str
    sell_price: Decimal | None = None
    base_price: Decimal | None = None
    buy_price: Decimal | None = None
    buy_rate: Decimal | None = None
    sell_rate: Decimal | None = None
    coupon_type: str | None = None
    rate_type: str | None = None
    rate_unit: str | None = None
    source: str = SOURCE_BRAPI

    @property
    def valuation_price(self) -> Decimal | None:
        """Price used to value a holding: sell price, else base price."""
        return (
            self.sell_price if self.sell_price is not None else self.base_price
        )

    @property
    def is_on_sale(self) -> bool:
        return self.buy_price is not None

    def to_price_point(self) -> PricePoint | None:
        price = self.valuation_price
        if price is None:
            return None
        timestamp = datetime.combine(
            self.base_date, datetime.min.time(), SAO_PAULO
        )
        return PricePoint(
            symbol=self.slug, price=price, timestamp=timestamp, currency="BRL"
        )

    def as_metadata(self) -> dict[str, Any]:
        """JSON-safe snapshot stored on the asset next to its price."""

        def text(value):
            return str(value) if value is not None else None

        return {
            "base_date": self.base_date.isoformat(),
            "buy_rate": text(self.buy_rate),
            "sell_rate": text(self.sell_rate),
            "buy_price": text(self.buy_price),
            "sell_price": text(self.sell_price),
            "base_price": text(self.base_price),
            "rate_type": self.rate_type,
            "rate_unit": self.rate_unit,
            "coupon_type": self.coupon_type,
            "on_sale": self.is_on_sale,
            "source": self.source,
        }


def _parse_iso_date(value: Any) -> date | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _quote_from_brapi(item: Any) -> TesouroBondQuote | None:
    if not isinstance(item, dict):
        return None
    slug = str(item.get("symbol") or "").strip().lower()
    maturity = _parse_iso_date(item.get("maturityDate"))
    base_date = _parse_iso_date(item.get("baseDate"))
    if not slug or maturity is None or base_date is None:
        return None
    rate_info = (
        item.get("rateInfo") if isinstance(item.get("rateInfo"), dict) else {}
    )
    return TesouroBondQuote(
        slug=slug,
        bond_type=str(item.get("bondType") or slug),
        maturity_date=maturity,
        base_date=base_date,
        indexer=_INDEXER_FROM_BRAPI.get(
            str(item.get("indexer") or "").lower(), ""
        ),
        sell_price=_decimal(item.get("sellPrice")),
        base_price=_decimal(item.get("basePrice")),
        buy_price=_decimal(item.get("buyPrice")),
        buy_rate=_decimal(item.get("buyRate")),
        sell_rate=_decimal(item.get("sellRate")),
        coupon_type=item.get("couponType"),
        rate_type=rate_info.get("rateType"),
        rate_unit=rate_info.get("rateUnit"),
        source=SOURCE_BRAPI,
    )


# -- official CSV ---------------------------------------------------------


@dataclass
class TesouroCsvRow:
    bond_type: str
    maturity_date: date
    base_date: date
    buy_rate: Decimal | None
    sell_rate: Decimal | None
    buy_price: Decimal | None
    sell_price: Decimal | None
    base_price: Decimal | None

    @property
    def family(self) -> frozenset[str]:
        return bond_family(self.bond_type)


def _br_decimal(value: str | None) -> Decimal | None:
    """Parse a Brazilian-format number ('18.925,53'); blank -> None."""
    text = (value or "").strip()
    if not text:
        return None
    try:
        return Decimal(text.replace(".", "").replace(",", "."))
    except InvalidOperation:
        return None


def _br_date(value: str | None) -> date | None:
    try:
        return datetime.strptime((value or "").strip(), "%d/%m/%Y").date()
    except ValueError:
        return None


def parse_tesouro_csv(text: str) -> Iterator[TesouroCsvRow]:
    """Yield rows of the official 'PrecoTaxaTesouroDireto.csv'.

    The file is ';'-separated with comma decimals and dd/mm/yyyy dates. Rows
    with a missing name or unparseable dates are skipped.
    """
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")), delimiter=";")
    for raw in reader:
        row = {
            _tokens_key(k): (v or "").strip()
            for k, v in raw.items()
            if k is not None
        }
        bond_type = row.get("tipo titulo", "")
        maturity = _br_date(row.get("data vencimento"))
        base_date = _br_date(row.get("data base"))
        if not bond_type or maturity is None or base_date is None:
            continue
        yield TesouroCsvRow(
            bond_type=bond_type,
            maturity_date=maturity,
            base_date=base_date,
            buy_rate=_br_decimal(row.get("taxa compra manha")),
            sell_rate=_br_decimal(row.get("taxa venda manha")),
            buy_price=_br_decimal(row.get("pu compra manha")),
            sell_price=_br_decimal(row.get("pu venda manha")),
            base_price=_br_decimal(row.get("pu base manha")),
        )


def _tokens_key(header: str) -> str:
    """Normalize a CSV header: lowercase, no accents, single spaces."""
    ascii_text = (
        unicodedata.normalize("NFKD", header)
        .encode("ascii", "ignore")
        .decode("ascii")
    )
    return " ".join(ascii_text.lower().split())


class TesouroTransparenteClient:
    """Downloads and parses the official Tesouro Direto price CSV."""

    def __init__(
        self,
        url: str | None = None,
        session: Any = None,
        timeout: float = 60,
        cache_seconds: int | None = None,
    ):
        self.url = url or _setting("TESOURO_CSV_URL", DEFAULT_CSV_URL)
        self.session = session or requests.Session()
        self.timeout = timeout
        self.cache_seconds = int(
            cache_seconds
            if cache_seconds is not None
            else _setting("TESOURO_CACHE_SECONDS", 6 * 60 * 60)
        )
        self._rows: list[TesouroCsvRow] | None = None
        self._loaded_at = 0.0

    def rows(self) -> list[TesouroCsvRow]:
        """All rows, downloading at most once per cache window."""
        fresh = time.monotonic() - self._loaded_at < self.cache_seconds
        if self._rows is not None and fresh:
            return self._rows
        try:
            response = self.session.get(self.url, timeout=self.timeout)
        except (requests.RequestException, OSError) as exc:
            raise DataSourceError(
                f"Tesouro Transparente download failed: {type(exc).__name__}"
            ) from None
        if response.status_code != 200:
            raise DataSourceError(
                f"Tesouro Transparente returned HTTP {response.status_code}"
            )
        content = response.content
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = content.decode("latin-1")
        self._rows = list(parse_tesouro_csv(text))
        self._loaded_at = time.monotonic()
        logger.info(
            f"Loaded {len(self._rows)} Tesouro Direto rows from the official CSV"
        )
        return self._rows

    def latest_quotes(
        self, slugs: Iterable[str]
    ) -> dict[str, TesouroBondQuote]:
        wanted = {}
        for slug in slugs:
            family, maturity = parse_tesouro_slug(slug)
            wanted[(family, maturity)] = slug
        latest: dict[str, TesouroCsvRow] = {}
        for row in self.rows():
            slug = wanted.get((row.family, row.maturity_date))
            if slug and (
                slug not in latest or row.base_date > latest[slug].base_date
            ):
                latest[slug] = row
        return {
            slug: self._to_quote(slug, row) for slug, row in latest.items()
        }

    def history(
        self, slug: str, start: date, end: date
    ) -> list[TesouroCsvRow]:
        family, maturity = parse_tesouro_slug(slug)
        rows = [
            r
            for r in self.rows()
            if r.family == family
            and r.maturity_date == maturity
            and start <= r.base_date <= end
        ]
        return sorted(rows, key=lambda r: r.base_date)

    @staticmethod
    def _to_quote(slug: str, row: TesouroCsvRow) -> TesouroBondQuote:
        return TesouroBondQuote(
            slug=slug,
            bond_type=row.bond_type,
            maturity_date=row.maturity_date,
            base_date=row.base_date,
            indexer=_indexer_for_family(row.family),
            sell_price=row.sell_price,
            base_price=row.base_price,
            buy_price=row.buy_price,
            buy_rate=row.buy_rate,
            sell_rate=row.sell_rate,
            source=SOURCE_CSV,
        )


# -- adapter --------------------------------------------------------------


class TesouroAdapter(BaseDataSourceAdapter):
    """Tesouro Direto bonds priced in BRL, keyed by brapi bond code."""

    max_symbol_length = 64

    def __init__(
        self,
        client: BrapiClient | None = None,
        csv_client: TesouroTransparenteClient | None = None,
    ):
        super().__init__("tesouro_direto")
        self.client = client or BrapiClient()
        self.csv_client = csv_client or TesouroTransparenteClient()

    def supports_symbol(self, symbol: str) -> bool:
        return is_tesouro_slug(symbol)

    def _validate_symbol(self, symbol: str) -> str:
        if not isinstance(symbol, str) or not symbol.strip():
            raise InvalidSymbolError("Symbol must be a non-empty string")
        slug = symbol.strip().lower()
        if len(slug) > self.max_symbol_length:
            raise InvalidSymbolError("Bond code too long")
        parse_tesouro_slug(slug)
        return slug

    # -- quotes -----------------------------------------------------------

    def get_bond_quotes(
        self, slugs: list[str]
    ) -> dict[str, TesouroBondQuote | None]:
        """Latest quote per bond; brapi first, then the CSV for any gaps.

        Raises only when both sources fail. When brapi was rate limited and
        the CSV also failed, RateLimitError is raised so callers back off.
        """
        wanted: list[str] = []
        for slug in slugs:
            normalized = self._validate_symbol(slug)
            if normalized not in wanted:
                wanted.append(normalized)
        results: dict[str, TesouroBondQuote | None] = {s: None for s in wanted}

        brapi_error: DataSourceError | None = None
        try:
            for batch in _chunks(wanted, MAX_BONDS_PER_REQUEST):
                payload = self.client.get(
                    "/api/v2/treasury/indicators", {"symbols": ",".join(batch)}
                )
                for item in (payload or {}).get("results") or []:
                    quote = _quote_from_brapi(item)
                    if quote and quote.slug in results:
                        results[quote.slug] = quote
        except DataSourceError as exc:
            brapi_error = exc
            logger.warning(
                f"brapi Tesouro quotes unavailable ({type(exc).__name__}); "
                "falling back to Tesouro Transparente CSV"
            )

        missing = [slug for slug, quote in results.items() if quote is None]
        if missing:
            try:
                results.update(self.csv_client.latest_quotes(missing))
            except DataSourceError as csv_error:
                if brapi_error is not None:
                    if isinstance(brapi_error, RateLimitError):
                        raise brapi_error
                    raise DataSourceError(
                        f"Tesouro Direto prices unavailable from brapi and CSV: {csv_error}"
                    ) from None
                logger.warning(f"Tesouro CSV fallback failed: {csv_error}")
        return results

    def get_current_price(self, symbol: str) -> PricePoint | None:
        slug = self._validate_symbol(symbol)
        quote = self.get_bond_quotes([slug]).get(slug)
        return quote.to_price_point() if quote else None

    def bulk_get_current(
        self, symbols: list[str]
    ) -> dict[str, PricePoint | None]:
        results: dict[str, PricePoint | None] = {}
        valid: list[str] = []
        for symbol in symbols:
            try:
                valid.append(self._validate_symbol(symbol))
            except InvalidSymbolError:
                results[symbol] = None
        if valid:
            for slug, quote in self.get_bond_quotes(valid).items():
                results[slug] = quote.to_price_point() if quote else None
        return results

    # -- history ----------------------------------------------------------

    def fetch_historical(
        self, symbol: str, period: str = "1y", interval: str = "1d"
    ) -> HistoricalSeries:
        slug = self._validate_symbol(symbol)
        if interval != "1d":
            raise DataSourceError(
                "Tesouro Direto prices are daily; use interval='1d'"
            )
        end = date.today()
        if period == "max":
            start = _FIRST_CSV_DATE
        elif period == "ytd":
            start = date(end.year, 1, 1)
        elif period in _PERIOD_DAYS:
            start = end - timedelta(days=_PERIOD_DAYS[period])
        else:
            raise DataSourceError(
                f"Unsupported period for Tesouro Direto: {period}"
            )

        points: list[HistoricalPricePoint] = []
        try:
            payload = self.client.get(
                "/api/v2/treasury/indicators/history",
                {
                    "symbols": slug,
                    "startDate": start.isoformat(),
                    "endDate": end.isoformat(),
                    "sortOrder": "asc",
                },
            )
            for series in (payload or {}).get("results") or []:
                if not isinstance(series, dict):
                    continue
                for row in series.get("history") or []:
                    if not isinstance(row, dict):
                        continue
                    day = _parse_iso_date(row.get("baseDate"))
                    price = _decimal(row.get("sellPrice"))
                    if price is None:
                        price = _decimal(row.get("basePrice"))
                    if day and price is not None:
                        points.append(self._point(slug, day, price))
        except DataSourceError as exc:
            logger.warning(
                f"brapi Tesouro history unavailable ({type(exc).__name__}); using CSV"
            )
            for row in self.csv_client.history(slug, start, end):
                price = (
                    row.sell_price
                    if row.sell_price is not None
                    else row.base_price
                )
                if price is not None:
                    points.append(self._point(slug, row.base_date, price))

        return HistoricalSeries(
            symbol=slug, data_points=points, start_date=start, end_date=end
        )

    @staticmethod
    def _point(slug: str, day: date, price: Decimal) -> HistoricalPricePoint:
        return HistoricalPricePoint(
            symbol=slug,
            date=day,
            open_price=price,
            high_price=price,
            low_price=price,
            close_price=price,
            adjusted_close=price,
        )

    # -- reference data ---------------------------------------------------

    def get_company_info(self, symbol: str) -> CompanyInfo | None:
        slug = self._validate_symbol(symbol)
        quote = self.get_bond_quotes([slug]).get(slug)
        if quote is None:
            return None
        return CompanyInfo(
            symbol=slug,
            name=f"{quote.bond_type} {quote.maturity_date.year}",
            currency="BRL",
            exchange="TESOURO_DIRETO",
        )

    def list_bonds(self, max_pages: int = 20) -> list[TesouroBondQuote]:
        """All bonds brapi lists, for pickers and discovery."""
        bonds: list[TesouroBondQuote] = []
        for page in range(1, max_pages + 1):
            payload = self.client.get(
                "/api/v2/treasury/list", {"page": page, "limit": 100}
            )
            for item in (payload or {}).get("results") or []:
                quote = _quote_from_brapi(item)
                if quote:
                    bonds.append(quote)
            pagination = (payload or {}).get("pagination") or {}
            if not pagination.get("hasNextPage"):
                break
        return bonds


__all__ = [
    "TesouroAdapter",
    "TesouroBondQuote",
    "TesouroTransparenteClient",
    "bond_family",
    "is_tesouro_slug",
    "parse_tesouro_csv",
    "parse_tesouro_slug",
]
