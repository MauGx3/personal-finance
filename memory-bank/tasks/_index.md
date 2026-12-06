# Tasks Index

## In Progress

- [TASK002] Open PR for Portainer deploy artifacts - PR created, awaiting reviewers/labels and CI
- [TASK006] Rationalize test suite coverage - Legacy suites skipped, analytics metrics module + docs/tests landed, full pytest run green

## Pending

- [TASK004] Implement realtime price streamer/service - Replace NotImplemented and placeholder returns in `personal_finance/realtime/services.py` with an MVP polling/websocket implementation and tests
- [TASK005] Complete DataProfiler services & validators - Replace placeholder passes in `personal_finance/data_profiler/services.py` and `validators.py` with end-to-end validation flow and tests

## Completed

- [TASK003] Implement robust data source service (yfinance) - Placeholders replaced with real yfinance data; done as the first part of TASK007 (2026-12-06)
- [TASK007] Brazilian assets: B3 stocks/FIIs and Tesouro Direto (issue #15) - brapi + Tesouro adapters, routing, scheduled refresh, per-currency valuation (2026-12-06)

- [TASK001] Initialize memory bank - memory bank files created and task scaffolding completed
