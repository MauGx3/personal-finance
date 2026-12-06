# [TASK007] - Brazilian assets: B3 stocks/FIIs and Tesouro Direto

**Status:** Completed

**Added:** 2026-12-06

**Updated:** 2026-12-06

## Overview

Issue #15. Hold and value B3-listed stocks/FIIs and Tesouro Direto bonds in
BRL alongside existing holdings. Includes TASK003 (real yfinance data).

## What was built

- `data_sources/brapi_adapter.py` - B3 quotes/history via brapi.dev.
- `data_sources/tesouro_adapter.py` - Tesouro Direto via brapi, official
  Tesouro Transparente CSV as fallback. Bonds valued at sell price.
- `data_sources/services.py` - `route_for()` table (tesouro / b3 / default),
  `RoutedDataSourceService`, routed `DataSourceManager`; placeholder sources
  (Stockdex, Alpha Vantage) no longer invent prices.
- `data_sources/tasks.py` + beat schedule in `config/celery_app.py`.
- `assets.Asset` - FII and TESOURO_DIRETO types, `external_id`,
  `maturity_date`, `indexer`, stored market data, `update_price_data()`.
- `portfolios` - per-currency valuation; mixed portfolios have no total.

## Decisions

See `docs/spikes/brazilian-market-data-providers-spike.md`.

## Known gaps (not done here)

- Brazilian tax rules (day trade, FII, Tesouro IR) - future tax-app work.
- Broker account sync, order placement.
- FX conversion for a single cross-currency total.
- Pre-existing: backtesting migration drift (`backtesting_strategy.user_id`),
  `assets.Portfolio`/`portfolios.Portfolio` `related_name` clash that fails
  `manage.py check`, unmigrated drift in assets/tax/backtesting.
