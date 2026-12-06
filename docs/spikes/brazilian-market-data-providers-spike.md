# Spike: data providers for B3 stocks, FIIs and Tesouro Direto

- **Date:** 2026-12-06
- **Issue:** #15 (Brazilian broker / B3 integration)
- **Status:** Decided

## Decision

| Data | Primary source | Fallback |
| --- | --- | --- |
| B3 stocks, FIIs, units, BDRs (quotes, history, profile) | brapi.dev `/api/v2/stocks/quote`, `/api/v2/stocks/historical` | Yahoo Finance via `yfinance`, ticker with `.SA` suffix |
| Tesouro Direto (rates, unit prices, history) | brapi.dev `/api/v2/treasury/indicators`, `/api/v2/treasury/indicators/history` | Tesouro Transparente CSV `PrecoTaxaTesouroDireto.csv` |

All Brazilian prices are stored and valued in **BRL**. No currency conversion
happens when prices are stored.

## What was checked

Checked on 2026-12-06 against brapi's published OpenAPI document
(`https://brapi.dev/openapi.json`), the Tesouro Transparente dataset page, and
live keyless calls to `/api/v2/stocks/quote?symbols=PETR4`,
`/api/v2/stocks/historical?symbols=PETR4&range=5d` and
`/api/v2/treasury/indicators?symbols=tesouro-selic-01032031`. The live
responses matched the documented schemas and the test fixtures field for
field.

- Without a token, only PETR4, MGLU3, VALE3 and ITUB4 work; other tickers
  (MXRF11 included) answer HTTP 401 `MISSING_TOKEN`. The Tesouro endpoint
  answered without a token.
- History bars are stamped at midnight São Paulo time (e.g. `1796353200` =
  2026-12-04 03:00 UTC), so the UTC calendar date is the trading day.

The opt-in live test (`BRAPI_LIVE_TESTS=1`) repeats these checks.

### brapi.dev

- Base URL `https://brapi.dev`, token sent as `Authorization: Bearer <token>`.
- `GET /api/v2/stocks/quote?symbols=PETR4,VALE3` returns
  `results[] = {requestedSymbol, symbol, changed, data}`, where `data` holds
  `regularMarketPrice`, `regularMarketPreviousClose`, `regularMarketDayHigh`,
  `regularMarketDayLow`, `regularMarketVolume`, `regularMarketTime` (ISO 8601),
  `currency`, `shortName`, `longName`, `marketCap`.
  - Unknown tickers are left out of `results`; if none are found the API
    answers 404.
  - Renamed tickers resolve to the current one: `changed: true` and
    `requestedSymbol` holds the old ticker.
  - How many tickers fit in one call depends on the plan. The adapter sends
    a configurable batch size (`BRAPI_MAX_SYMBOLS_PER_REQUEST`, default 1,
    safe for the free plan).
- `GET /api/v2/stocks/historical?symbols=…&range=1y&interval=1d` returns
  `data.historicalDataPrice[] = {date (unix seconds), open, high, low, close,
  volume, adjustedClose}`; default sort order is descending.
- Error codes documented: 400, 401, 403, 404, 429, 500.
- **Difference from the original plan:** there is no `/api/v2/treasury`
  endpoint. Tesouro data is under `/api/v2/treasury/list`,
  `/api/v2/treasury/indicators` (latest, up to 20 bonds per call) and
  `/api/v2/treasury/indicators/history` (daily series, default last 12 months).
- Bond codes look like `tesouro-selic-01032031` (name + maturity `DDMMYYYY`).
  `indexer` is one of `selic`, `prefixado`, `ipca`, `igpm`; Renda+ and Educa+
  use `ipca`.
- Rates: `buyRate` and `sellRate` mean different things per indexer; `rateInfo`
  says which (spread over Selic, nominal rate, real rate over IPCA/IGP-M).
  The adapter stores them as returned and never mixes them into a "price".
- Prices: `buyPrice` (what an investor pays), `sellPrice` (what an investor
  receives selling back early), `basePrice`.

### Valuation rule for Tesouro bonds

A held bond is valued at **`sellPrice`**, the unit price the Treasury pays an
investor who sells before maturity. That is the amount the holding could be
turned into today. When the bond is not currently offered for sale (`buyPrice`
empty), `sellPrice` is still published. If `sellPrice` is missing, `basePrice`
is used. `buyPrice` is never used for valuation.

### Tesouro Transparente CSV (fallback)

- Download: `https://www.tesourotransparente.gov.br/ckan/dataset/df56aa42-484a-4a59-8184-7676580c81e3/resource/796d2059-14e9-44e3-80c9-2d9e30b405c1/download/precotaxatesourodireto.csv`
- About 14 MiB with full history since 2002, updated once per business day.
- `;`-separated, comma decimal separator, dates `dd/mm/yyyy`.
- Columns: `Tipo Titulo;Data Vencimento;Data Base;Taxa Compra Manha;Taxa Venda Manha;PU Compra Manha;PU Venda Manha;PU Base Manha`.
- Bonds that are not on sale have empty buy rate and buy price.
- Rows are matched to brapi bond codes by family (Selic, Prefixado, IPCA+,
  Renda+, Educa+, IGP-M, with or without semiannual coupons) and maturity date.

### Yahoo Finance

- Already a dependency. B3 tickers use the `.SA` suffix (`PETR4.SA`); quotes
  are in BRL. Needs no API key. It is the fallback for B3 quotes, not for
  Tesouro Direto (Yahoo does not carry those bonds).

## Free-plan limits

brapi's limits change over time and published sources disagree, so the code
does not hard-code a quota. Instead:

- quotes are cached (B3: `BRAPI_QUOTE_CACHE_SECONDS`, default 900 s; Tesouro:
  `TESOURO_CACHE_SECONDS`, default 6 h);
- the refresh task skips assets updated within the cache window;
- an HTTP 429 raises `RateLimitError`, the service falls back to Yahoo
  Finance, and the scheduled task stops early instead of retrying.

Check the current plan limits at https://brapi.dev/pricing before raising the
refresh frequency.
