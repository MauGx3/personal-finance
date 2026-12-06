Data Sources
============

Market-data adapters, symbol routing and scheduled price refresh.

.. currentmodule:: personal_finance.data_sources

.. contents:: Table of Contents
   :local:
   :depth: 2

Overview
--------

Every provider implements :class:`~personal_finance.data_sources.adapter.BaseDataSourceAdapter`
(``get_current_price``, ``fetch_historical``, ``bulk_get_current``,
``get_company_info``) and returns the dataclasses in
:mod:`personal_finance.data_sources.types`. Prices are :class:`decimal.Decimal`
and carry the currency they are quoted in. Nothing is converted between
currencies when prices are stored.

.. list-table:: Adapters
   :header-rows: 1

   * - Adapter
     - Covers
     - Currency
   * - ``YFinanceAdapter``
     - US and other Yahoo Finance symbols; B3 with the ``.SA`` suffix
     - From the symbol suffix (``.SA`` is BRL), else USD
   * - ``BrapiAdapter``
     - B3 stocks, FIIs, units and BDRs (``PETR4``, ``MXRF11``)
     - BRL
   * - ``TesouroAdapter``
     - Tesouro Direto bonds by bond code (``tesouro-selic-01032031``)
     - BRL
   * - ``MockAdapter``
     - Deterministic prices for tests
     - USD

Routing
-------

:func:`~personal_finance.data_sources.services.route_for` sends each symbol to a
provider chain. The first provider that returns a price wins.

.. list-table::
   :header-rows: 1

   * - Route
     - Symbols
     - Providers, in order
     - Cache
   * - ``tesouro``
     - ``tesouro-<name>-<DDMMYYYY>``
     - brapi ``/api/v2/treasury/indicators``, then the Tesouro Transparente CSV
     - ``TESOURO_CACHE_SECONDS`` (6 h)
   * - ``b3``
     - ``AAAA9``, ``AAAA99`` (optionally ``.SA``)
     - brapi ``/api/v2/stocks/quote``, then Yahoo Finance ``.SA``
     - ``BRAPI_QUOTE_CACHE_SECONDS`` (15 min)
   * - ``default``
     - everything else
     - Yahoo Finance
     - 5 min

Two entry points use the same table:

* :class:`~personal_finance.data_sources.services.RoutedDataSourceService`
  (``get_market_data_service()``) returns the dataclasses above. A provider that
  answers HTTP 429 is skipped for 15 minutes, and when every provider fails the
  last price seen in the past week is returned.
* ``data_source_manager`` (:class:`~personal_finance.data_sources.services.DataSourceManager`)
  returns ``PriceData`` with previous close, day range, ``source`` and, for
  Tesouro bonds, ``metadata["tesouro"]``. The price-update command, the assets
  API and the realtime service use it.

Tesouro Direto valuation
------------------------

A held bond is valued at its **sell price** (the amount the Treasury pays an
investor who sells before maturity), or the base price when no sell price is
published. The buy price is never used for valuation. Buy and sell rates are
stored as returned, together with ``rate_type``:

* ``spreadOverSelic`` - Tesouro Selic: spread over the Selic rate, not the
  total return;
* ``nominalAnnualRate`` - Prefixado;
* ``realAnnualRateOverIpca`` / ``realAnnualRateOverIgpm`` - IPCA+, Renda+,
  Educa+, IGP-M+.

Scheduled refresh
-----------------

Declared in ``config/celery_app.py`` and implemented in
:mod:`personal_finance.data_sources.tasks`:

* ``refresh_b3_quotes`` - every 15 minutes, 10:00-18:00, weekdays.
* ``refresh_tesouro_prices`` - 11:41 and 17:41, weekdays.

Only assets in an open position or holding are refreshed. Assets refreshed
within the cache window are skipped, overlapping runs are skipped, a failed
lookup never overwrites a stored price, and a Tesouro price never moves
backwards in time. Run once by hand with::

    python manage.py shell -c "from personal_finance.data_sources.tasks import refresh_b3_quotes; print(refresh_b3_quotes(force=True))"

Configuration
-------------

.. list-table::
   :header-rows: 1

   * - Setting
     - Default
     - Meaning
   * - ``BRAPI_API_KEY``
     - empty
     - brapi.dev token. Without it only PETR4, MGLU3, VALE3 and ITUB4 work.
   * - ``BRAPI_MAX_SYMBOLS_PER_REQUEST``
     - ``1``
     - Tickers per quote call (raise on paid plans).
   * - ``BRAPI_QUOTE_CACHE_SECONDS``
     - ``900``
     - B3 quote reuse window; also the refresh task's skip window.
   * - ``TESOURO_CACHE_SECONDS``
     - ``21600``
     - Tesouro price reuse window and CSV re-download interval.
   * - ``TESOURO_STALE_AFTER_DAYS``
     - ``4``
     - Days before ``Asset.is_price_stale`` flags a bond price.
   * - ``TESOURO_CSV_URL``
     - official dataset
     - Tesouro Transparente CSV used as fallback.

Testing
-------

All tests run offline with recorded payloads in
``personal_finance/data_sources/tests/fixtures/brapi/``. Live checks against
brapi run only when asked::

    BRAPI_LIVE_TESTS=1 pytest personal_finance/data_sources/tests/test_brapi_live.py

Decision record: ``docs/spikes/brazilian-market-data-providers-spike.md``.

API
---

.. automodule:: personal_finance.data_sources.brapi_adapter
   :members: BrapiAdapter, BrapiClient, BrapiAuthError, is_b3_ticker

.. automodule:: personal_finance.data_sources.tesouro_adapter
   :members: TesouroAdapter, TesouroBondQuote, TesouroTransparenteClient

.. automodule:: personal_finance.data_sources.tasks
   :members: refresh_b3_quotes, refresh_tesouro_prices
