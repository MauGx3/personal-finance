"""brapi.dev adapter for B3-listed stocks, FIIs, units and BDRs.

API reference: https://brapi.dev/docs (OpenAPI at https://brapi.dev/openapi.json).
Decision record: docs/spikes/brazilian-market-data-providers-spike.md.

Prices are returned in BRL. The free plan accepts one ticker per request and
serves delayed quotes, so ``bulk_get_current`` fans out in batches of
``BRAPI_MAX_SYMBOLS_PER_REQUEST`` (default 1). The API token is read from the
``BRAPI_API_KEY`` setting/environment variable and is never logged.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import requests

try:
    from loguru import logger
except ImportError:  # pragma: no cover - loguru is a project dependency
    import logging

    logger = logging.getLogger(__name__)

from .adapter import (
    BaseDataSourceAdapter,
    DataSourceError,
    InvalidSymbolError,
    RateLimitError,
)
from .types import (
    CompanyInfo,
    HistoricalPricePoint,
    HistoricalSeries,
    PricePoint,
)

DEFAULT_BASE_URL = "https://brapi.dev"
DEFAULT_TIMEOUT_SECONDS = 10
DEFAULT_MAX_SYMBOLS_PER_REQUEST = 1

# Four letters, then a 1-2 digit class (3 = ON, 4 = PN, 11 = units/FIIs/ETFs,
# 34 = BDRs), with an optional trailing letter (e.g. fractional "F").
_B3_TICKER_RE = re.compile(r"^[A-Z]{4}[0-9]{1,2}[A-Z]?$")

# Values accepted by /api/v2/stocks/historical (OpenAPI enums).
VALID_RANGES = {
    "1d",
    "2d",
    "5d",
    "7d",
    "1mo",
    "3mo",
    "6mo",
    "1y",
    "2y",
    "5y",
    "10y",
    "ytd",
    "max",
}
VALID_INTERVALS = {
    "1m",
    "2m",
    "5m",
    "15m",
    "30m",
    "60m",
    "90m",
    "1h",
    "1d",
    "5d",
    "1wk",
    "1mo",
    "3mo",
}


class BrapiAuthError(DataSourceError):
    """brapi rejected the request because the API token is missing or wrong."""


def _setting(name: str, default: Any) -> Any:
    """Read a Django setting, then the environment, then ``default``."""
    try:
        from django.conf import settings
        from django.core.exceptions import ImproperlyConfigured
    except ImportError:  # pragma: no cover - Django not installed
        return os.environ.get(name, default)
    try:
        if settings.configured and hasattr(settings, name):
            return getattr(settings, name)
    except ImproperlyConfigured:  # pragma: no cover - settings not set up
        logger.debug("Django settings unavailable; reading %s from env", name)
    return os.environ.get(name, default)


def _strip_sa(symbol: str) -> str:
    symbol = symbol.strip().upper()
    return symbol.removesuffix(".SA")


def is_b3_ticker(symbol: Any) -> bool:
    """True if ``symbol`` looks like a B3 ticker (``PETR4``, ``MXRF11``, ``PETR4.SA``)."""
    if not isinstance(symbol, str) or not symbol.strip():
        return False
    return bool(_B3_TICKER_RE.match(_strip_sa(symbol)))


def _decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return result if result.is_finite() else None


def _int(value: Any) -> int | None:
    number = _decimal(value)
    return int(number) if number is not None else None


def _parse_timestamp(value: Any) -> datetime:
    """Parse brapi's ISO 8601 quote time; fall back to now (UTC)."""
    if isinstance(value, str) and value:
        try:
            # Python 3.11+ parses a trailing "Z" as UTC.
            return datetime.fromisoformat(value)
        except ValueError:
            pass
    return datetime.now(UTC)


def _chunks(items: list[str], size: int) -> Iterable[list[str]]:
    size = max(1, int(size))
    for start in range(0, len(items), size):
        yield items[start : start + size]


class BrapiClient:
    """Thin HTTP client for brapi.dev.

    Maps HTTP status codes onto the data-source exception hierarchy and keeps
    the token out of logs and error messages.
    """

    def __init__(
        self,
        token: str | None = None,
        base_url: str | None = None,
        timeout: float | None = None,
        session: Any = None,
    ):
        self.token = (
            token
            if token is not None
            else str(_setting("BRAPI_API_KEY", "") or "")
        )
        self.base_url = (
            base_url or _setting("BRAPI_BASE_URL", DEFAULT_BASE_URL)
        ).rstrip("/")
        self.timeout = float(
            timeout
            or _setting("BRAPI_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS)
        )
        self.session = session or requests.Session()

    def get(self, path: str, params: dict[str, Any]) -> dict | None:
        """GET ``path``; return parsed JSON, or None on 404 (nothing found)."""
        url = f"{self.base_url}{path}"
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        try:
            response = self.session.get(
                url, params=params, headers=headers, timeout=self.timeout
            )
        except requests.RequestException as exc:
            logger.warning(
                f"brapi request to {path} failed: {type(exc).__name__}"
            )
            raise DataSourceError(
                f"brapi request failed: {type(exc).__name__}"
            ) from None

        status = response.status_code
        if status == 404:
            return None
        if status == 429:
            raise RateLimitError(
                "brapi rate limit or plan quota reached (HTTP 429)"
            )
        if status in (401, 403):
            raise BrapiAuthError(
                f"brapi refused the request (HTTP {status}). Check BRAPI_API_KEY "
                "and whether your plan covers this endpoint or ticker."
            )
        if status >= 400:
            raise DataSourceError(f"brapi returned HTTP {status} for {path}")

        try:
            payload = response.json()
        except ValueError:
            raise DataSourceError(
                f"brapi returned invalid JSON for {path}"
            ) from None
        if not isinstance(payload, dict):
            raise DataSourceError(
                f"brapi returned an unexpected payload for {path}"
            )
        return payload


@dataclass
class BrapiQuote:
    """Everything the quote endpoint returns that the platform stores."""

    requested_symbol: str
    symbol: str
    price: Decimal
    timestamp: datetime
    currency: str = "BRL"
    previous_close: Decimal | None = None
    day_high: Decimal | None = None
    day_low: Decimal | None = None
    volume: int | None = None
    market_cap: Decimal | None = None
    short_name: str | None = None
    long_name: str | None = None

    def to_price_point(self) -> PricePoint:
        return PricePoint(
            symbol=self.requested_symbol,
            price=self.price,
            timestamp=self.timestamp,
            currency=self.currency,
            volume=self.volume,
        )


class BrapiAdapter(BaseDataSourceAdapter):
    """B3 stocks, FIIs, units and BDRs from brapi.dev, priced in BRL."""

    max_symbol_length = 12

    def __init__(
        self,
        client: BrapiClient | None = None,
        max_symbols_per_request: int | None = None,
    ):
        super().__init__("brapi")
        self.client = client or BrapiClient()
        self.max_symbols_per_request = int(
            max_symbols_per_request
            or _setting(
                "BRAPI_MAX_SYMBOLS_PER_REQUEST",
                DEFAULT_MAX_SYMBOLS_PER_REQUEST,
            )
        )
        # Old ticker -> current ticker, from the most recent quote call.
        self.last_renames: dict[str, str] = {}

    # -- symbols ----------------------------------------------------------

    def supports_symbol(self, symbol: str) -> bool:
        return is_b3_ticker(symbol)

    def _validate_symbol(self, symbol: str) -> str:
        if not isinstance(symbol, str) or not symbol.strip():
            raise InvalidSymbolError("Symbol must be a non-empty string")
        normalized = _strip_sa(symbol)
        if not _B3_TICKER_RE.match(normalized):
            raise InvalidSymbolError(f"Not a B3 ticker: {normalized[:20]}")
        return normalized

    # -- quotes -----------------------------------------------------------

    def get_quote_details(
        self, symbols: list[str]
    ) -> dict[str, BrapiQuote | None]:
        """Fetch full quotes keyed by the requested (normalized) ticker.

        Raises RateLimitError / BrapiAuthError / DataSourceError from the
        client; tickers brapi does not know map to None.
        """
        wanted: list[str] = []
        for symbol in symbols:
            normalized = self._validate_symbol(symbol)
            if normalized not in wanted:
                wanted.append(normalized)

        results: dict[str, BrapiQuote | None] = {s: None for s in wanted}
        self.last_renames = {}
        for batch in _chunks(wanted, self.max_symbols_per_request):
            payload = self.client.get(
                "/api/v2/stocks/quote", {"symbols": ",".join(batch)}
            )
            for quote in self._parse_quotes(payload):
                if quote.requested_symbol in results:
                    results[quote.requested_symbol] = quote
        return results

    def _parse_quotes(self, payload: dict | None) -> list[BrapiQuote]:
        quotes: list[BrapiQuote] = []
        for item in (payload or {}).get("results") or []:
            if not isinstance(item, dict):
                continue
            data = item.get("data")
            requested = str(
                item.get("requestedSymbol") or item.get("symbol") or ""
            )
            requested = _strip_sa(requested)
            price = _decimal((data or {}).get("regularMarketPrice"))
            if not requested or not isinstance(data, dict) or price is None:
                continue
            current = _strip_sa(str(item.get("symbol") or requested))
            if item.get("changed") and current != requested:
                self.last_renames[requested] = current
                logger.info(f"B3 ticker {requested} now trades as {current}")
            quotes.append(
                BrapiQuote(
                    requested_symbol=requested,
                    symbol=current,
                    price=price,
                    timestamp=_parse_timestamp(data.get("regularMarketTime")),
                    currency=str(data.get("currency") or "BRL"),
                    previous_close=_decimal(
                        data.get("regularMarketPreviousClose")
                    ),
                    day_high=_decimal(data.get("regularMarketDayHigh")),
                    day_low=_decimal(data.get("regularMarketDayLow")),
                    volume=_int(data.get("regularMarketVolume")),
                    market_cap=_decimal(data.get("marketCap")),
                    short_name=data.get("shortName"),
                    long_name=data.get("longName"),
                )
            )
        return quotes

    def get_current_price(self, symbol: str) -> PricePoint | None:
        quote = self.get_quote_details([symbol]).get(
            self._validate_symbol(symbol)
        )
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
            for key, quote in self.get_quote_details(valid).items():
                results[key] = quote.to_price_point() if quote else None
        return results

    # -- history ----------------------------------------------------------

    def fetch_historical(
        self, symbol: str, period: str = "1y", interval: str = "1d"
    ) -> HistoricalSeries:
        symbol = self._validate_symbol(symbol)
        if period not in VALID_RANGES:
            raise DataSourceError(f"Unsupported period for brapi: {period}")
        if interval not in VALID_INTERVALS:
            raise DataSourceError(
                f"Unsupported interval for brapi: {interval}"
            )

        payload = self.client.get(
            "/api/v2/stocks/historical",
            {
                "symbols": symbol,
                "range": period,
                "interval": interval,
                "sortOrder": "asc",
            },
        )
        points: list[HistoricalPricePoint] = []
        for item in (payload or {}).get("results") or []:
            data = item.get("data") if isinstance(item, dict) else None
            for bar in (data or {}).get("historicalDataPrice") or []:
                point = self._parse_bar(symbol, bar)
                if point:
                    points.append(point)

        today = date.today()
        return HistoricalSeries(
            symbol=symbol,
            data_points=points,
            start_date=points[0].date if points else today,
            end_date=points[-1].date if points else today,
        )

    @staticmethod
    def _parse_bar(symbol: str, bar: Any) -> HistoricalPricePoint | None:
        if not isinstance(bar, dict):
            return None
        close = _decimal(bar.get("close"))
        timestamp = _int(bar.get("date"))
        if close is None or timestamp is None:
            return None
        return HistoricalPricePoint(
            symbol=symbol,
            date=datetime.fromtimestamp(timestamp, tz=UTC).date(),
            open_price=_decimal(bar.get("open")) or close,
            high_price=_decimal(bar.get("high")) or close,
            low_price=_decimal(bar.get("low")) or close,
            close_price=close,
            volume=_int(bar.get("volume")) or 0,
            adjusted_close=_decimal(bar.get("adjustedClose")),
        )

    # -- profile ----------------------------------------------------------

    def get_company_info(self, symbol: str) -> CompanyInfo | None:
        quote = self.get_quote_details([symbol]).get(
            self._validate_symbol(symbol)
        )
        if quote is None:
            return None
        return CompanyInfo(
            symbol=quote.requested_symbol,
            name=(quote.long_name or quote.short_name or quote.symbol).strip(),
            market_cap=quote.market_cap,
            currency=quote.currency,
            exchange="B3",
        )


__all__ = [
    "BrapiAdapter",
    "BrapiAuthError",
    "BrapiClient",
    "BrapiQuote",
    "is_b3_ticker",
]
