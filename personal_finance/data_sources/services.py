"""Financial data source integrations with fallback mechanisms.

This module provides robust data source management with automatic failover
to ensure reliable access to financial data from multiple providers.
Implements the circuit breaker pattern for reliability.

The new DataSourceService class provides a modern, adapter-based interface
while maintaining backward compatibility with existing DataSourceBase implementations.
"""

# Handle optional dependencies gracefully
try:
    from loguru import logger
except ImportError:
    import logging

    logger = logging.getLogger(__name__)
    logger.setLevel(logging.INFO)
    if not logger.hasHandlers():
        handler = logging.StreamHandler()
        formatter = logging.Formatter(
            "%(asctime)s | %(levelname)s | %(name)s | %(message)s"
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)

from abc import ABC, abstractmethod
from decimal import Decimal
from datetime import datetime, date, timedelta
from dataclasses import dataclass

# For compatibility with built-in type hints
try:
    # Python 3.10+ has built-in union types, but keep Optional for compatibility
    from typing import Optional, Dict, List, Any
except ImportError:
    pass

try:
    from django.conf import settings
    from django.core.cache import cache
    from django.utils import timezone

    DJANGO_AVAILABLE = True
except ImportError:
    # Fallback for when Django is not available
    DJANGO_AVAILABLE = False
    settings = None

    class FakeCache:
        def get(self, key):
            logger.warning(
                "FakeCache: Attempted to get key '%s' but caching is disabled (Django not available).",
                key,
            )
            return None

        def set(self, key, value, timeout=None):
            logger.warning(
                "FakeCache: Attempted to set key '%s' but caching is disabled (Django not available).",
                key,
            )

    cache = FakeCache()

    class FakeTimezone:
        @staticmethod
        def now():
            return datetime.now()

    timezone = FakeTimezone()

# Import new types and adapters
from .types import PricePoint, HistoricalSeries, CompanyInfo
from .adapter import (
    BaseDataSourceAdapter,
    YFinanceAdapter,
    MockAdapter,
    DataSourceError,
    RateLimitError,
    InvalidSymbolError,
    currency_for_yahoo_symbol,
    _is_missing,
)
from .brapi_adapter import BrapiAdapter, is_b3_ticker
from .tesouro_adapter import TesouroAdapter, is_tesouro_slug
from .types import HistoricalPricePoint

# Using logger imported above


@dataclass
class PriceData:
    """Standardized price data structure.

    Represents price information from any data source in a consistent format
    for easy consumption by the application.
    """

    symbol: str
    current_price: Decimal
    previous_close: Optional[Decimal] = None
    day_high: Optional[Decimal] = None
    day_low: Optional[Decimal] = None
    volume: Optional[int] = None
    market_cap: Optional[Decimal] = None
    currency: str = "USD"
    last_updated: datetime = None
    # Which provider answered (e.g. "brapi", "yahoo_finance").
    source: str = ""
    # Provider-specific extras, e.g. Tesouro Direto rates under "tesouro".
    metadata: Optional[Dict[str, Any]] = None

    def __post_init__(self):
        if self.last_updated is None:
            self.last_updated = timezone.now()


@dataclass
class HistoricalData:
    """Historical price data structure."""

    symbol: str
    date: date
    open_price: Decimal
    high_price: Decimal
    low_price: Decimal
    close_price: Decimal
    adjusted_close: Optional[Decimal] = None
    volume: int = 0
    dividend_amount: Decimal = Decimal("0")
    split_ratio: Decimal = Decimal("1")


# DataSourceError and RateLimitError are imported from .adapter so the whole
# package raises (and callers catch) one exception hierarchy.


class APIError(DataSourceError):
    """Exception raised for API-related errors."""

    pass


def _normalize_symbol(symbol) -> str:
    """Strip and upper-case a symbol; non-strings become an empty string."""
    if not isinstance(symbol, str):
        return ""
    return symbol.strip().upper()


def _cached(key: str, expected_type):
    """Return a cache entry only if it has the expected type.

    A stale or corrupt entry (for example one written by an older code
    version) is treated as a miss rather than returned to callers.
    """
    value = cache.get(key)
    if value is not None and isinstance(value, expected_type):
        return value
    return None


class DataSourceService:
    """Modern data source service with adapter pattern.

    This service provides a clean, testable interface for financial data
    by using dependency injection of data source adapters. It supports
    caching, error handling, and can be easily mocked for testing.
    """

    def __init__(
        self, adapter: BaseDataSourceAdapter, cache_timeout: int = 300
    ):
        """Initialize service with an adapter.

        Args:
            adapter: Data source adapter to use for fetching data
            cache_timeout: Cache timeout in seconds (default: 5 minutes)
        """
        self.adapter = adapter
        self.cache_timeout = cache_timeout

    def get_current_price(self, symbol: str) -> PricePoint | None:
        """Get current price for a symbol with caching.

        Args:
            symbol: Stock symbol (e.g., "AAPL")

        Returns:
            PricePoint with current price data or None if unavailable

        Raises:
            DataSourceError: If there's an error fetching data
        """
        symbol = _normalize_symbol(symbol)
        if not symbol:
            return None

        # Check cache first
        cache_key = f"price_{self.adapter.name}_{symbol}"
        cached_data = _cached(cache_key, PricePoint)
        if cached_data:
            logger.debug(f"Cache hit for {symbol}")
            return cached_data

        try:
            price_point = self.adapter.get_current_price(symbol)

            if price_point:
                # Cache successful result
                cache.set(cache_key, price_point, self.cache_timeout)
                logger.info(
                    f"Fetched current price for {symbol}: "
                    f"{price_point.price} {price_point.currency}"
                )

            return price_point

        except Exception as e:
            logger.error(f"Error fetching current price for {symbol}: {e}")
            raise DataSourceError(
                f"Failed to get current price for {symbol}: {e}"
            )

    def fetch_historical(
        self, symbol: str, period: str = "1y", interval: str = "1d"
    ) -> HistoricalSeries:
        """Fetch historical data for a symbol.

        Args:
            symbol: Stock symbol (e.g., "AAPL")
            period: Time period (e.g., "1d", "5d", "1mo", "1y", etc.)
            interval: Data interval (e.g., "1d", "1wk", "1mo")

        Returns:
            HistoricalSeries with price data points

        Raises:
            DataSourceError: If there's an error fetching data
        """
        symbol = _normalize_symbol(symbol)
        if not symbol:
            raise DataSourceError("Symbol cannot be empty")

        # Cache key includes period and interval
        cache_key = (
            f"historical_{self.adapter.name}_{symbol}_{period}_{interval}"
        )
        cached_data = _cached(cache_key, HistoricalSeries)
        if cached_data:
            logger.debug(f"Cache hit for historical data: {symbol}")
            return cached_data

        try:
            historical_series = self.adapter.fetch_historical(
                symbol, period, interval
            )

            # Cache for longer time since historical data doesn't change much
            cache.set(
                cache_key, historical_series, self.cache_timeout * 12
            )  # 1 hour default
            logger.info(
                f"Fetched {len(historical_series.data_points)} historical points for {symbol}"
            )

            return historical_series

        except Exception as e:
            logger.error(f"Error fetching historical data for {symbol}: {e}")
            raise DataSourceError(
                f"Failed to fetch historical data for {symbol}: {e}"
            )

    def bulk_get_current(
        self, symbols: list[str]
    ) -> dict[str, PricePoint | None]:
        """Get current prices for multiple symbols efficiently.

        Args:
            symbols: List of stock symbols

        Returns:
            Dictionary mapping symbols to PricePoint objects (None if unavailable)

        Raises:
            DataSourceError: If there's a critical error in bulk fetching
        """
        if not symbols:
            return {}

        # Clean and validate symbols
        cleaned_symbols = []
        for symbol in symbols:
            normalized = _normalize_symbol(symbol)
            if normalized:
                cleaned_symbols.append(normalized)

        if not cleaned_symbols:
            return {}

        # Check cache for each symbol first
        results = {}
        symbols_to_fetch = []

        for symbol in cleaned_symbols:
            cache_key = f"price_{self.adapter.name}_{symbol}"
            cached_data = _cached(cache_key, PricePoint)
            if cached_data:
                results[symbol] = cached_data
            else:
                symbols_to_fetch.append(symbol)

        # Fetch uncached symbols
        if symbols_to_fetch:
            try:
                fetched_data = self.adapter.bulk_get_current(symbols_to_fetch)

                # Cache the results and merge with cached data
                for symbol, price_point in fetched_data.items():
                    results[symbol] = price_point
                    if price_point:
                        cache_key = f"price_{self.adapter.name}_{symbol}"
                        cache.set(cache_key, price_point, self.cache_timeout)

                logger.info(
                    f"Bulk fetched prices for {len(symbols_to_fetch)} symbols"
                )

            except Exception as e:
                logger.error(f"Error in bulk fetch: {e}")
                # Fall back to individual calls for unfetched symbols
                for symbol in symbols_to_fetch:
                    try:
                        results[symbol] = self.get_current_price(symbol)
                    except Exception as individual_error:
                        logger.warning(
                            f"Individual fetch failed for {symbol}: {individual_error}"
                        )
                        results[symbol] = None

        return results

    def get_company_info(self, symbol: str) -> CompanyInfo | None:
        """Get company information for a symbol.

        Args:
            symbol: Stock symbol

        Returns:
            CompanyInfo object or None if unavailable
        """
        symbol = _normalize_symbol(symbol)
        if not symbol:
            return None

        # Cache company info for longer since it changes infrequently
        cache_key = f"company_{self.adapter.name}_{symbol}"
        cached_data = _cached(cache_key, CompanyInfo)
        if cached_data:
            return cached_data

        try:
            company_info = self.adapter.get_company_info(symbol)
            if company_info:
                cache.set(
                    cache_key, company_info, self.cache_timeout * 48
                )  # 4 hours default

            return company_info

        except Exception as e:
            logger.warning(f"Error fetching company info for {symbol}: {e}")
            return None


# Factory function to create service instances
def create_yfinance_service() -> DataSourceService:
    """Create a DataSourceService configured with YFinance adapter."""
    return DataSourceService(YFinanceAdapter())


def create_mock_service() -> DataSourceService:
    """Create a DataSourceService configured with Mock adapter for testing."""
    return DataSourceService(MockAdapter())


# ---------------------------------------------------------------------------
# Symbol routing
# ---------------------------------------------------------------------------
# One table decides which providers price a symbol, in fallback order:
#
#   route      symbols                         providers (first that answers wins)
#   ---------  ------------------------------  ----------------------------------
#   tesouro    tesouro-selic-01032031, ...     TesouroAdapter (brapi, then official CSV)
#   b3         PETR4, MXRF11, PETR4.SA, ...    BrapiAdapter, then Yahoo Finance (.SA)
#   default    everything else (AAPL, ...)     Yahoo Finance
#
# If every provider fails, the last price seen in the past week is returned.

ROUTE_TESOURO = "tesouro"
ROUTE_B3 = "b3"
ROUTE_DEFAULT = "default"
LAST_KNOWN_PRICE_SECONDS = 7 * 24 * 60 * 60
RATE_LIMIT_COOLDOWN_SECONDS = 15 * 60


def route_for(symbol: str) -> str:
    """Name of the route that prices ``symbol``."""
    if is_tesouro_slug(symbol):
        return ROUTE_TESOURO
    if is_b3_ticker(symbol):
        return ROUTE_B3
    return ROUTE_DEFAULT


def _route_symbol(route: str, symbol: str) -> str:
    """Canonical form of a symbol within its route."""
    if route == ROUTE_TESOURO:
        return symbol.strip().lower()
    symbol = symbol.strip().upper()
    if route == ROUTE_B3 and symbol.endswith(".SA"):
        symbol = symbol[:-3]
    return symbol


def _setting_int(name: str, default: int) -> int:
    try:
        return int(getattr(settings, name, default)) if settings else default
    except Exception:
        return default


class YahooB3Adapter(BaseDataSourceAdapter):
    """Yahoo Finance for B3 tickers: adds ``.SA`` going out, strips it coming back.

    Results stay keyed by the plain B3 ticker, so callers never see the
    Yahoo-specific suffix.
    """

    max_symbol_length = 12

    def __init__(self, inner: Optional[BaseDataSourceAdapter] = None):
        super().__init__("yahoo_finance_b3")
        self.inner = inner or YFinanceAdapter()

    @staticmethod
    def _to_yahoo(symbol: str) -> str:
        symbol = symbol.strip().upper()
        return symbol if symbol.endswith(".SA") else f"{symbol}.SA"

    @staticmethod
    def _plain(symbol: str) -> str:
        return symbol[:-3] if symbol.upper().endswith(".SA") else symbol

    def supports_symbol(self, symbol: str) -> bool:
        return is_b3_ticker(symbol)

    def _rekey(
        self, point: Optional[PricePoint], symbol: str
    ) -> Optional[PricePoint]:
        if point is not None:
            point.symbol = self._plain(symbol.strip().upper())
            point.currency = "BRL"
        return point

    def get_current_price(self, symbol: str) -> Optional[PricePoint]:
        return self._rekey(
            self.inner.get_current_price(self._to_yahoo(symbol)), symbol
        )

    def bulk_get_current(
        self, symbols: List[str]
    ) -> Dict[str, Optional[PricePoint]]:
        mapping = {self._to_yahoo(s): s for s in symbols}
        raw = self.inner.bulk_get_current(list(mapping))
        return {
            self._plain(mapping.get(k, k).strip().upper()): self._rekey(
                v, mapping.get(k, k)
            )
            for k, v in raw.items()
        }

    def fetch_historical(
        self, symbol: str, period: str = "1y", interval: str = "1d"
    ):
        series = self.inner.fetch_historical(
            self._to_yahoo(symbol), period, interval
        )
        plain = self._plain(symbol.strip().upper())
        series.symbol = plain
        for point in series.data_points:
            point.symbol = plain
        return series

    def get_company_info(self, symbol: str) -> Optional[CompanyInfo]:
        info = self.inner.get_company_info(self._to_yahoo(symbol))
        if info is not None:
            info.symbol = self._plain(info.symbol)
            info.currency = "BRL"
            info.exchange = "B3"
        return info


def default_routes() -> Dict[str, List[BaseDataSourceAdapter]]:
    """Provider chains used in production."""
    return {
        ROUTE_TESOURO: [TesouroAdapter()],
        ROUTE_B3: [BrapiAdapter(), YahooB3Adapter()],
        ROUTE_DEFAULT: [YFinanceAdapter()],
    }


def default_cache_seconds() -> Dict[str, int]:
    return {
        ROUTE_TESOURO: _setting_int("TESOURO_CACHE_SECONDS", 6 * 60 * 60),
        ROUTE_B3: _setting_int("BRAPI_QUOTE_CACHE_SECONDS", 15 * 60),
        ROUTE_DEFAULT: 300,
    }


class RoutedDataSourceService:
    """Prices any symbol by routing it to the right provider chain.

    Same public methods as :class:`DataSourceService`. Each route has its
    own cache lifetime (minutes for B3 quotes, hours for Tesouro, which
    changes once per business day), so dashboards do not spend the brapi
    quota. A provider that answers HTTP 429 is skipped for
    ``RATE_LIMIT_COOLDOWN_SECONDS``.
    """

    def __init__(
        self,
        routes: Optional[Dict[str, List[BaseDataSourceAdapter]]] = None,
        cache_seconds: Optional[Dict[str, int]] = None,
    ):
        self.routes = routes if routes is not None else default_routes()
        self.cache_seconds = cache_seconds or default_cache_seconds()

    # -- cache helpers ----------------------------------------------------

    @staticmethod
    def _cache_key(route: str, symbol: str) -> str:
        return f"routed_price:{route}:{symbol}"

    @staticmethod
    def _last_known_key(route: str, symbol: str) -> str:
        return f"routed_last_price:{route}:{symbol}"

    @staticmethod
    def _cooldown_key(adapter: BaseDataSourceAdapter) -> str:
        return f"routed_rate_limited:{adapter.name}"

    def _remember(self, route: str, symbol: str, point: PricePoint) -> None:
        cache.set(
            self._cache_key(route, symbol),
            point,
            self.cache_seconds.get(route, 300),
        )
        cache.set(
            self._last_known_key(route, symbol),
            point,
            LAST_KNOWN_PRICE_SECONDS,
        )

    def _available(self, adapter: BaseDataSourceAdapter) -> bool:
        return not cache.get(self._cooldown_key(adapter))

    def _on_error(
        self, adapter: BaseDataSourceAdapter, exc: Exception, what: str
    ) -> None:
        if isinstance(exc, RateLimitError):
            cache.set(
                self._cooldown_key(adapter), True, RATE_LIMIT_COOLDOWN_SECONDS
            )
            logger.warning(
                f"{adapter.name} rate limited; skipping it for "
                f"{RATE_LIMIT_COOLDOWN_SECONDS // 60} min"
            )
        else:
            logger.warning(
                f"{adapter.name} failed for {what}: {type(exc).__name__}: {exc}"
            )

    def _resolve(self, symbol: str, route: Optional[str]) -> tuple:
        normalized = _normalize_symbol(symbol)
        if not normalized:
            return None, None
        route = route or route_for(normalized)
        if route not in self.routes:
            raise DataSourceError(f"Unknown route: {route}")
        return route, _route_symbol(route, normalized)

    # -- public API -------------------------------------------------------

    def get_current_price(
        self, symbol: str, route: Optional[str] = None
    ) -> Optional[PricePoint]:
        """Latest price, trying the route's providers in order.

        Returns None if every provider answered "unknown symbol". Raises
        DataSourceError only if every provider failed and no price was seen
        in the past week.
        """
        route, symbol = self._resolve(symbol, route)
        if not symbol:
            return None
        cached = _cached(self._cache_key(route, symbol), PricePoint)
        if cached:
            return cached

        errors = 0
        for adapter in self.routes[route]:
            if not self._available(adapter):
                errors += 1
                continue
            try:
                point = adapter.get_current_price(symbol)
            except InvalidSymbolError:
                continue
            except DataSourceError as exc:
                self._on_error(adapter, exc, symbol)
                errors += 1
                continue
            except Exception as exc:  # unexpected provider bug
                self._on_error(adapter, exc, symbol)
                errors += 1
                continue
            if point is not None:
                self._remember(route, symbol, point)
                return point

        if errors:
            last = _cached(self._last_known_key(route, symbol), PricePoint)
            if last:
                logger.warning(
                    f"All providers failed for {symbol}; using last known price"
                )
                return last
            raise DataSourceError(f"No provider could price {symbol}")
        return None

    def bulk_get_current(
        self, symbols: List[str]
    ) -> Dict[str, Optional[PricePoint]]:
        """Prices for many symbols; each route is asked in bulk, gaps go down the chain."""
        results: Dict[str, Optional[PricePoint]] = {}
        pending: Dict[str, List[str]] = {}
        for raw in symbols or []:
            route, symbol = self._resolve(raw, None)
            if not symbol or symbol in results:
                continue
            cached = _cached(self._cache_key(route, symbol), PricePoint)
            results[symbol] = cached
            if not cached:
                pending.setdefault(route, []).append(symbol)

        for route, wanted in pending.items():
            for adapter in self.routes[route]:
                if not wanted:
                    break
                if not self._available(adapter):
                    continue
                try:
                    answers = adapter.bulk_get_current(wanted)
                except DataSourceError as exc:
                    self._on_error(adapter, exc, f"{len(wanted)} symbols")
                    continue
                for symbol in list(wanted):
                    point = answers.get(symbol)
                    if point is not None:
                        results[symbol] = point
                        self._remember(route, symbol, point)
                        wanted.remove(symbol)
            for symbol in wanted:
                results[symbol] = _cached(
                    self._last_known_key(route, symbol), PricePoint
                )
        return results

    def fetch_historical(
        self,
        symbol: str,
        period: str = "1y",
        interval: str = "1d",
        route: Optional[str] = None,
    ) -> HistoricalSeries:
        route, symbol = self._resolve(symbol, route)
        if not symbol:
            raise DataSourceError("Symbol cannot be empty")
        key = f"routed_history:{route}:{symbol}:{period}:{interval}"
        cached = _cached(key, HistoricalSeries)
        if cached:
            return cached
        last_error: Optional[Exception] = None
        for adapter in self.routes[route]:
            if not self._available(adapter):
                continue
            try:
                series = adapter.fetch_historical(symbol, period, interval)
            except DataSourceError as exc:
                self._on_error(adapter, exc, symbol)
                last_error = exc
                continue
            if series.data_points:
                cache.set(key, series, self.cache_seconds.get(route, 300) * 4)
                return series
        if last_error:
            raise DataSourceError(
                f"No provider has history for {symbol}: {last_error}"
            )
        return HistoricalSeries(
            symbol=symbol,
            data_points=[],
            start_date=date.today(),
            end_date=date.today(),
        )

    def get_company_info(
        self, symbol: str, route: Optional[str] = None
    ) -> Optional[CompanyInfo]:
        route, symbol = self._resolve(symbol, route)
        if not symbol:
            return None
        for adapter in self.routes[route]:
            if not self._available(adapter):
                continue
            try:
                info = adapter.get_company_info(symbol)
            except DataSourceError as exc:
                self._on_error(adapter, exc, symbol)
                continue
            if info is not None:
                return info
        return None


def create_market_data_service() -> RoutedDataSourceService:
    """Service that prices US, B3 and Tesouro Direto symbols."""
    return RoutedDataSourceService()


class DataSourceBase(ABC):
    """Abstract base class for financial data sources.

    Defines the interface that all data source implementations must follow,
    ensuring consistent behavior across different providers.
    """

    def __init__(self, name: str, api_key: Optional[str] = None):
        self.name = name
        self.api_key = api_key
        self._circuit_breaker_failures = 0
        self._circuit_breaker_last_failure = None
        self._circuit_breaker_threshold = 5
        self._circuit_breaker_timeout = timedelta(minutes=15)

    @abstractmethod
    def get_current_price(self, symbol: str) -> Optional[PriceData]:
        """Get current price data for a symbol.

        Args:
            symbol: Stock symbol or ticker

        Returns:
            PriceData object or None if unavailable

        Raises:
            DataSourceError: If there's an error fetching data
        """
        pass

    @abstractmethod
    def get_historical_data(
        self, symbol: str, start_date: date, end_date: date
    ) -> List[HistoricalData]:
        """Get historical price data for a symbol.

        Args:
            symbol: Stock symbol or ticker
            start_date: Start date for historical data
            end_date: End date for historical data

        Returns:
            List of HistoricalData objects

        Raises:
            DataSourceError: If there's an error fetching data
        """
        pass

    @abstractmethod
    def search_symbol(self, query: str) -> List[Dict[str, str]]:
        """Search for symbols matching a query.

        Args:
            query: Search query (company name, symbol, etc.)

        Returns:
            List of dictionaries with symbol information
        """
        pass

    @abstractmethod
    def get_company_info(self, symbol: str) -> Optional[Dict[str, Any]]:
        """Get company/asset information.

        Args:
            symbol: Stock symbol or ticker

        Returns:
            Dictionary with company information or None
        """
        pass

    def is_available(self) -> bool:
        """Check if the data source is currently available.

        Implements circuit breaker pattern to avoid calling failing services.

        Returns:
            True if service is available, False otherwise
        """
        if self._circuit_breaker_failures >= self._circuit_breaker_threshold:
            if (
                self._circuit_breaker_last_failure
                and timezone.now() - self._circuit_breaker_last_failure
                < self._circuit_breaker_timeout
            ):
                return False
            else:
                # Reset circuit breaker after timeout
                self._circuit_breaker_failures = 0
                self._circuit_breaker_last_failure = None

        return True

    def _record_failure(self):
        """Record a failure for circuit breaker pattern."""
        self._circuit_breaker_failures += 1
        self._circuit_breaker_last_failure = timezone.now()
        logger.warning(
            f"Data source {self.name} failure #{self._circuit_breaker_failures}"
        )

    def _record_success(self):
        """Record a success, resetting circuit breaker."""
        self._circuit_breaker_failures = 0
        self._circuit_breaker_last_failure = None


class YahooFinanceSource(DataSourceBase):
    """Yahoo Finance data source for the legacy ``DataSourceManager``.

    Delegates to :class:`YFinanceAdapter` so the legacy manager (used by the
    price-update command, the assets API and the realtime service) gets the
    same real yfinance data as :class:`DataSourceService`. B3 symbols use the
    ``.SA`` suffix and are priced in BRL.
    """

    def __init__(self, adapter: Optional[YFinanceAdapter] = None):
        super().__init__("Yahoo Finance")
        self._adapter = adapter or YFinanceAdapter()

    def get_current_price(self, symbol: str) -> Optional[PriceData]:
        """Get the latest price, day range and previous close for ``symbol``.

        Returns None when Yahoo has no recent data for the symbol.
        """
        if not self.is_available():
            return None

        cache_key = f"yahoo_price_{symbol}"
        cached_data = _cached(cache_key, PriceData)
        if cached_data:
            return cached_data

        try:
            symbol = self._adapter._validate_symbol(symbol)
            import yfinance as yf

            # Two sessions give today's bar plus the previous close.
            hist = yf.Ticker(symbol).history(period="5d", interval="1d")
            if hist is None or hist.empty:
                logger.warning(
                    "Yahoo Finance has no recent data for %s", symbol
                )
                self._record_success()
                return None

            last = hist.iloc[-1]
            previous_close = (
                Decimal(str(hist["Close"].iloc[-2])) if len(hist) > 1 else None
            )
            volume = last.get("Volume")
            price_data = PriceData(
                symbol=symbol,
                current_price=Decimal(str(last["Close"])),
                previous_close=previous_close,
                day_high=Decimal(str(last["High"])),
                day_low=Decimal(str(last["Low"])),
                volume=None if _is_missing(volume) else int(volume),
                currency=currency_for_yahoo_symbol(symbol),
                last_updated=hist.index[-1].to_pydatetime(),
                source="yahoo_finance",
            )

            cache.set(cache_key, price_data, 60)
            self._record_success()
            return price_data

        except InvalidSymbolError:
            raise
        except Exception as e:
            logger.error("Yahoo Finance error for %s: %s", symbol, e)
            self._record_failure()
            raise APIError(f"Yahoo Finance API error: {e}")

    def get_historical_data(
        self, symbol: str, start_date: date, end_date: date
    ) -> List[HistoricalData]:
        """Get daily bars between ``start_date`` and ``end_date`` inclusive."""
        if not self.is_available():
            return []

        try:
            series = self._adapter.fetch_historical_range(
                symbol, start_date, end_date
            )
            self._record_success()
            return [
                HistoricalData(
                    symbol=p.symbol,
                    date=p.date,
                    open_price=p.open_price,
                    high_price=p.high_price,
                    low_price=p.low_price,
                    close_price=p.close_price,
                    adjusted_close=p.adjusted_close,
                    volume=p.volume,
                )
                for p in series.data_points
            ]
        except InvalidSymbolError:
            raise
        except Exception as e:
            logger.error("Yahoo Finance historical data error: %s", e)
            self._record_failure()
            raise APIError(f"Yahoo Finance historical data error: {e}")

    def search_symbol(self, query: str) -> List[Dict[str, str]]:
        """Symbol search is not offered through this source."""
        return []

    def get_company_info(self, symbol: str) -> Optional[Dict[str, Any]]:
        """Get company information as a plain dictionary."""
        info = self._adapter.get_company_info(symbol)
        if info is None:
            return None
        return {
            "symbol": info.symbol,
            "name": info.name,
            "sector": info.sector,
            "industry": info.industry,
            "market_cap": info.market_cap,
            "currency": info.currency,
            "exchange": info.exchange,
        }


class _YahooB3Source(YahooFinanceSource):
    """Yahoo Finance fallback for B3 tickers (adds the ``.SA`` suffix)."""

    def __init__(self):
        super().__init__()
        self.name = "Yahoo Finance (B3)"

    def get_current_price(self, symbol: str) -> Optional[PriceData]:
        ticker = _route_symbol(ROUTE_B3, symbol)
        data = super().get_current_price(f"{ticker}.SA")
        if data is not None:
            data.symbol = ticker
            data.source = "yahoo_finance"
        return data

    def get_historical_data(
        self, symbol: str, start_date: date, end_date: date
    ) -> List[HistoricalData]:
        ticker = _route_symbol(ROUTE_B3, symbol)
        rows = super().get_historical_data(
            f"{ticker}.SA", start_date, end_date
        )
        for row in rows:
            row.symbol = ticker
        return rows


class StockdexSource(DataSourceBase):
    """Stockdx data source implementation.

    Alternative data source providing market data with
    fallback capabilities when Yahoo Finance is unavailable.
    """

    def __init__(self, api_key: Optional[str] = None):
        super().__init__("Stockdx", api_key)

    def get_current_price(self, symbol: str) -> Optional[PriceData]:
        """Get current price from Stockdx."""
        if not self.is_available():
            return None

        try:
            # Not implemented. This used to return a fixed 100.50, which made
            # any symbol Yahoo could not price look valid. No price is safer
            # than an invented one; implement a real stockdex call to enable.
            logger.debug(
                "Stockdx source not implemented; no price for %s", symbol
            )
            return None

        except Exception as e:
            logger.error("Stockdx error for %s: %s", symbol, e)
            self._record_failure()
            raise APIError(f"Stockdx API error: {e}")

    def get_historical_data(
        self, symbol: str, start_date: date, end_date: date
    ) -> List[HistoricalData]:
        """Get historical data from Stockdx."""
        if not self.is_available():
            return []

        try:
            # Placeholder implementation
            return []
        except Exception as e:
            logger.error("Stockdx historical data error: %s", e)
            self._record_failure()
            raise APIError(f"Stockdx historical data error: {e}")

    def search_symbol(self, query: str) -> List[Dict[str, str]]:
        """Search symbols using Stockdx."""
        return []

    def get_company_info(self, symbol: str) -> Optional[Dict[str, Any]]:
        """Get company information from Stockdx."""
        return {}


class AlphaVantageSource(DataSourceBase):
    """Alpha Vantage data source implementation.

    Backup data source with API key requirements but
    reliable service for critical data needs.
    """

    def __init__(self, api_key: Optional[str] = None):
        super().__init__(
            "Alpha Vantage",
            api_key or getattr(settings, "ALPHA_VANTAGE_API_KEY", None),
        )

    def get_current_price(self, symbol: str) -> Optional[PriceData]:
        """Get current price from Alpha Vantage."""
        if not self.is_available() or not self.api_key:
            return None

        try:
            # Not implemented. This used to return a fixed 101.00 (see
            # StockdexSource); it now returns no price until a real call exists.
            logger.debug(
                "Alpha Vantage source not implemented; no price for %s", symbol
            )
            return None

        except Exception as e:
            logger.error("Alpha Vantage error for %s: %s", symbol, e)
            self._record_failure()
            raise APIError(f"Alpha Vantage API error: {e}")

    def get_historical_data(
        self, symbol: str, start_date: date, end_date: date
    ) -> List[HistoricalData]:
        """Get historical data from Alpha Vantage."""
        if not self.is_available() or not self.api_key:
            return []

        try:
            # Placeholder implementation
            return []
        except Exception as e:
            logger.error("Alpha Vantage historical data error: %s", e)
            self._record_failure()
            raise APIError(f"Alpha Vantage historical data error: {e}")

    def search_symbol(self, query: str) -> List[Dict[str, str]]:
        """Search symbols using Alpha Vantage."""
        return []

    def get_company_info(self, symbol: str) -> Optional[Dict[str, Any]]:
        """Get company information from Alpha Vantage."""
        return {}


class BrapiSource(DataSourceBase):
    """Legacy-manager wrapper for :class:`BrapiAdapter` (B3, BRL)."""

    def __init__(self, adapter: Optional[BrapiAdapter] = None):
        super().__init__("brapi")
        self._adapter = adapter

    @property
    def adapter(self) -> BrapiAdapter:
        if self._adapter is None:
            self._adapter = BrapiAdapter()
        return self._adapter

    def _fail(self, exc: Exception) -> None:
        self._record_failure()
        if isinstance(exc, RateLimitError):
            # Quota spent: open the breaker now instead of after 5 failures.
            self._circuit_breaker_failures = self._circuit_breaker_threshold

    def get_current_price(self, symbol: str) -> Optional[PriceData]:
        if not self.is_available():
            return None
        try:
            ticker = _route_symbol(ROUTE_B3, symbol)
            quote = self.adapter.get_quote_details([ticker]).get(ticker)
        except InvalidSymbolError:
            return None
        except DataSourceError as exc:
            self._fail(exc)
            raise
        self._record_success()
        if quote is None:
            return None
        return PriceData(
            symbol=quote.requested_symbol,
            current_price=quote.price,
            previous_close=quote.previous_close,
            day_high=quote.day_high,
            day_low=quote.day_low,
            volume=quote.volume,
            market_cap=quote.market_cap,
            currency=quote.currency,
            last_updated=quote.timestamp,
            source="brapi",
            metadata={"renamed_to": quote.symbol}
            if quote.symbol != quote.requested_symbol
            else None,
        )

    def get_historical_data(
        self, symbol: str, start_date: date, end_date: date
    ) -> List[HistoricalData]:
        if not self.is_available():
            return []
        days = (date.today() - start_date).days
        period = next(
            (
                p
                for p, d in (
                    ("5d", 5),
                    ("1mo", 31),
                    ("3mo", 92),
                    ("6mo", 183),
                    ("1y", 366),
                    ("2y", 731),
                    ("5y", 1827),
                    ("10y", 3653),
                )
                if days <= d
            ),
            "max",
        )
        try:
            series = self.adapter.fetch_historical(
                _route_symbol(ROUTE_B3, symbol), period, "1d"
            )
        except DataSourceError as exc:
            self._fail(exc)
            raise
        self._record_success()
        return _history_rows(series.data_points, start_date, end_date)

    def search_symbol(self, query: str) -> List[Dict[str, str]]:
        return []

    def get_company_info(self, symbol: str) -> Optional[Dict[str, Any]]:
        info = self.adapter.get_company_info(_route_symbol(ROUTE_B3, symbol))
        return (
            None
            if info is None
            else {
                "symbol": info.symbol,
                "name": info.name,
                "market_cap": info.market_cap,
                "currency": info.currency,
                "exchange": info.exchange,
            }
        )


class TesouroSource(DataSourceBase):
    """Legacy-manager wrapper for :class:`TesouroAdapter` (BRL, daily prices)."""

    def __init__(self, adapter: Optional[TesouroAdapter] = None):
        super().__init__("tesouro_direto")
        self._adapter = adapter

    @property
    def adapter(self) -> TesouroAdapter:
        if self._adapter is None:
            self._adapter = TesouroAdapter()
        return self._adapter

    def get_current_price(self, symbol: str) -> Optional[PriceData]:
        if not self.is_available():
            return None
        slug = _route_symbol(ROUTE_TESOURO, symbol)
        try:
            quote = self.adapter.get_bond_quotes([slug]).get(slug)
        except InvalidSymbolError:
            return None
        except DataSourceError:
            self._record_failure()
            raise
        self._record_success()
        if quote is None or quote.valuation_price is None:
            return None
        point = quote.to_price_point()
        return PriceData(
            symbol=slug,
            current_price=quote.valuation_price,
            currency="BRL",
            last_updated=point.timestamp,
            source=quote.source,
            metadata={"tesouro": quote.as_metadata()},
        )

    def get_historical_data(
        self, symbol: str, start_date: date, end_date: date
    ) -> List[HistoricalData]:
        if not self.is_available():
            return []
        try:
            series = self.adapter.fetch_historical(
                _route_symbol(ROUTE_TESOURO, symbol), "max", "1d"
            )
        except DataSourceError:
            self._record_failure()
            raise
        self._record_success()
        return _history_rows(series.data_points, start_date, end_date)

    def search_symbol(self, query: str) -> List[Dict[str, str]]:
        return []

    def get_company_info(self, symbol: str) -> Optional[Dict[str, Any]]:
        info = self.adapter.get_company_info(
            _route_symbol(ROUTE_TESOURO, symbol)
        )
        return (
            None
            if info is None
            else {
                "symbol": info.symbol,
                "name": info.name,
                "currency": info.currency,
                "exchange": info.exchange,
            }
        )


def _history_rows(
    points: List[HistoricalPricePoint], start: date, end: date
) -> List[HistoricalData]:
    return [
        HistoricalData(
            symbol=p.symbol,
            date=p.date,
            open_price=p.open_price,
            high_price=p.high_price,
            low_price=p.low_price,
            close_price=p.close_price,
            adjusted_close=p.adjusted_close,
            volume=p.volume,
        )
        for p in points
        if start <= p.date <= end
    ]


class DataSourceManager:
    """Manages multiple data sources with automatic fallbacks.

    Implements robust data fetching with multiple source fallbacks,
    circuit breaker patterns, and intelligent source selection based
    on reliability and performance.

    Symbols are routed with :func:`route_for`: Tesouro Direto bond codes go
    to :class:`TesouroSource`, B3 tickers to :class:`BrapiSource` then Yahoo
    Finance (``.SA``), and everything else to ``self.sources``.
    """

    def __init__(
        self,
        brapi_adapter: Optional[BrapiAdapter] = None,
        tesouro_adapter: Optional[TesouroAdapter] = None,
    ):
        """Initialize with default data sources in priority order.

        StockdexSource and AlphaVantageSource are not registered: they are
        not implemented and used to return invented prices.
        """
        self.sources = [YahooFinanceSource()]
        self.routes = {
            ROUTE_TESOURO: [TesouroSource(tesouro_adapter)],
            ROUTE_B3: [BrapiSource(brapi_adapter), _YahooB3Source()],
        }
        self._source_performance = {}

    def sources_for(self, symbol: str) -> List[DataSourceBase]:
        """Data sources to try for ``symbol``, in order."""
        return self.routes.get(route_for(symbol or ""), self.sources)

    def add_source(self, source: DataSourceBase, priority: int = None):
        """Add a new data source.

        Args:
            source: DataSourceBase implementation
            priority: Insert position (None to append)
        """
        if priority is not None:
            self.sources.insert(priority, source)
        else:
            self.sources.append(source)

    def get_current_price(self, symbol: str) -> Optional[PriceData]:
        """Get current price with automatic fallback.

        Tries each data source in order until one succeeds or all fail.

        Args:
            symbol: Stock symbol to fetch

        Returns:
            PriceData object or None if all sources fail
        """
        for source in self.sources_for(symbol):
            try:
                if source.is_available():
                    price_data = source.get_current_price(symbol)
                    if price_data:
                        logger.info(
                            f"Successfully fetched {symbol} from {source.name}"
                        )
                        self._record_source_success(source.name)
                        return price_data
            except (APIError, RateLimitError) as e:
                logger.warning(
                    f"Source {source.name} failed for {symbol}: {e}"
                )
                self._record_source_failure(source.name)
                continue
            except Exception as e:
                logger.error("Unexpected error from %s: %s", source.name, e)
                continue

        logger.error("All data sources failed for symbol: %s", symbol)
        return None

    def get_historical_data(
        self, symbol: str, start_date: date, end_date: date
    ) -> List[HistoricalData]:
        """Get historical data with automatic fallback."""
        for source in self.sources_for(symbol):
            try:
                if source.is_available():
                    historical_data = source.get_historical_data(
                        symbol, start_date, end_date
                    )
                    if historical_data:
                        logger.info(
                            f"Successfully fetched historical data for {symbol} from {source.name}"
                        )
                        return historical_data
            except (APIError, RateLimitError) as e:
                logger.warning(
                    f"Historical data source {source.name} failed: {e}"
                )
                continue
            except Exception as e:
                logger.error(
                    f"Unexpected historical data error from {source.name}: {e}"
                )
                continue

        logger.error("All sources failed for historical data: %s", symbol)
        return []

    def get_asset_info(self, symbol: str) -> Optional[Dict[str, Any]]:
        """Company/asset details from the first routed source that has them."""
        for source in self.sources_for(symbol):
            try:
                if source.is_available():
                    info = source.get_company_info(symbol)
                    if info:
                        return info
            except Exception as e:
                logger.warning(f"Asset info from {source.name} failed: {e}")
        return None

    def search_symbol(self, query: str) -> List[Dict[str, str]]:
        """Search symbols across all available sources."""
        all_results = []
        seen_symbols = set()

        for source in self.sources:
            try:
                if source.is_available():
                    results = source.search_symbol(query)
                    for result in results:
                        symbol = result.get("symbol", "")
                        if symbol and symbol not in seen_symbols:
                            all_results.append(result)
                            seen_symbols.add(symbol)
            except Exception as e:
                logger.warning(
                    "Symbol search failed for %s: %s", source.name, e
                )
                continue

        return all_results

    def get_source_status(self) -> Dict[str, Dict[str, Any]]:
        """Get status of all data sources.

        Returns:
            Dictionary with source names and their status information
        """
        status = {}
        routed = [s for chain in self.routes.values() for s in chain]
        for source in self.sources + routed:
            status[source.name] = {
                "available": source.is_available(),
                "failures": source._circuit_breaker_failures,
                "last_failure": source._circuit_breaker_last_failure,
                "performance": self._source_performance.get(source.name, {}),
            }
        return status

    def _record_source_success(self, source_name: str):
        """Record successful data fetch for performance tracking."""
        if source_name not in self._source_performance:
            self._source_performance[source_name] = {
                "successes": 0,
                "failures": 0,
                "last_success": None,
            }

        self._source_performance[source_name]["successes"] += 1
        self._source_performance[source_name]["last_success"] = timezone.now()

    def _record_source_failure(self, source_name: str):
        """Record failed data fetch for performance tracking."""
        if source_name not in self._source_performance:
            self._source_performance[source_name] = {
                "successes": 0,
                "failures": 0,
                "last_failure": None,
            }

        self._source_performance[source_name]["failures"] += 1
        self._source_performance[source_name]["last_failure"] = timezone.now()


# Global data source manager instance (legacy)
data_source_manager = DataSourceManager()

# Global modern data source service instance
data_source_service = create_yfinance_service()

_market_data_service: Optional[RoutedDataSourceService] = None


def get_market_data_service() -> RoutedDataSourceService:
    """Shared routed service (US via Yahoo, B3 via brapi, Tesouro Direto)."""
    global _market_data_service
    if _market_data_service is None:
        _market_data_service = create_market_data_service()
    return _market_data_service
