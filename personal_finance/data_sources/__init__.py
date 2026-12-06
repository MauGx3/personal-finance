"""Financial data sources module.

This module provides robust financial data source integrations with
adapter patterns for testability and flexibility.
"""

from .services import (
    DataSourceService,
    RoutedDataSourceService,
    create_yfinance_service,
    create_mock_service,
    create_market_data_service,
    get_market_data_service,
    route_for,
)
from .brapi_adapter import BrapiAdapter
from .tesouro_adapter import TesouroAdapter
from .adapter import YFinanceAdapter, MockAdapter, BaseDataSourceAdapter
from .types import (
    PricePoint,
    HistoricalSeries,
    HistoricalPricePoint,
    CompanyInfo,
)

__all__ = [
    "DataSourceService",
    "RoutedDataSourceService",
    "create_market_data_service",
    "get_market_data_service",
    "route_for",
    "BrapiAdapter",
    "TesouroAdapter",
    "create_yfinance_service",
    "create_mock_service",
    "YFinanceAdapter",
    "MockAdapter",
    "BaseDataSourceAdapter",
    "PricePoint",
    "HistoricalSeries",
    "HistoricalPricePoint",
    "CompanyInfo",
]
