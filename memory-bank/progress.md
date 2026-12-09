# Progress

Last updated: 2026-12-09

## 2026-12-09: backlog triage and review nits (#159, #160)

- Triage of the 37 open items (15 issues, 22 PRs): 2 fixed in this work,
  29 kept with a next step, 4 parked for Mauricio's decision (#204, #144,
  #206 merge order, #36), 2 closed as superseded (#200 by #203, #165 by
  the #159/#160 fix PR). The table is in that PR's description.
- #159 fixed: DataSourceService._normalize_symbol is the one normalization
  site; whitespace-only symbols count as empty; bulk requests dedup.
- #160 fixed: RealtimeService dedups by callback identity, unsubscribe
  removes all registrations and returns a count, unsubscribe_all exists,
  stop() clears subscribers; both ws.py endpoints track one callback per
  connection and clean up on unsubscribe and disconnect.
- Merge order: PR #206 fixes #159 too (module-level _normalize_symbol at
  the same four sites), so whichever merges second must reconcile.
- Found, not fixed: two DataSourceError classes (adapter.py and
  services.py) make three data-source tests fail; start_realtime_service
  rebinds a global that ws.py imported by value; the ws.py endpoints are
  not wired into config/asgi.py; start_price_feed.py has a syntax error.

## What works

- Repository structure stable with Django entrypoints (ASGI/WSGI) and Celery stub.
- Docs scaffold (Sphinx) and multiple usage guides present.
- Docker/Compose definitions for local and production.
- Memory Bank initialized with core context and tasks.

## What's left to build

- Data source service (yfinance adapter) with tests (TASK003)
- Realtime streaming/polling service (TASK004)
- DataProfiler services & validators (TASK005)
- Finalize Portainer PR metadata (labels/reviewers) (TASK002)

## Current status

- Active focus on deployment readiness and core data services.
- Portainer PR created (per task log) and awaiting labels/reviewers.

## Known issues

- Network-dependent tests must be avoided; need fixture strategy for market data.
- Ensure Decimal usage for monetary fields across services to avoid float drift.

## Next steps

1) Land TASK002 by adding reviewers/labels and merging after CI.
2) Implement TASK003 adapter/service with tests and fixtures.
3) Build TASK004 realtime polling with mock adapter; add websocket endpoint if feasible.
4) Finish TASK005 validation/profile flow.
