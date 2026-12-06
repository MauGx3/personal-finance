"""Scheduled price refresh for Brazilian assets.

Two Celery beat tasks (schedule in ``config/celery_app.py``):

* ``refresh_b3_quotes`` - B3 stocks and FIIs that someone holds, every 15
  minutes during the B3 session on weekdays. Goes through the routed
  ``data_source_manager`` (brapi first, Yahoo Finance ``.SA`` second).
* ``refresh_tesouro_prices`` - held Tesouro Direto bonds, on weekdays after
  the daily price update. One request covers up to 20 bonds.

Both are idempotent and quota-aware: assets refreshed within the cache
window are skipped, overlapping runs are skipped, a rate limit stops the run
instead of retrying, and a failed lookup never overwrites a stored price.
Logs carry symbols and counts only, never user data or API tokens.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from celery import shared_task
from django.conf import settings
from django.core.cache import cache
from django.db.models import Q
from django.utils import timezone

from personal_finance.assets.models import Asset

from .adapter import DataSourceError, RateLimitError
from .services import ROUTE_B3, data_source_manager
from .tesouro_adapter import SAO_PAULO, TesouroAdapter

try:
    from loguru import logger
except ImportError:  # pragma: no cover
    import logging

    logger = logging.getLogger(__name__)

B3_LOCK_KEY = "task_lock:refresh_b3_quotes"
TESOURO_LOCK_KEY = "task_lock:refresh_tesouro_prices"
LOCK_SECONDS = 10 * 60


def _held_assets():
    """Assets in at least one open position or holding."""
    return Asset.objects.filter(
        Q(positions__is_active=True)
        | Q(holdings__in_portfolio=True, holdings__quantity__gt=0),
        is_active=True,
    ).distinct()


def _fetched_key(asset: Asset) -> str:
    return f"b3_quote_fetched:{asset.pk}"


def _is_fresh(asset: Asset, max_age_seconds: int) -> bool:
    """True if the asset was fetched (or priced) within ``max_age_seconds``.

    ``last_price_update`` holds the *quote* time, which for delayed quotes is
    older than the fetch, so the fetch time is also tracked in the cache.
    """
    if cache.get(_fetched_key(asset)):
        return True
    if asset.last_price_update is None:
        return False
    return timezone.now() - asset.last_price_update < timedelta(
        seconds=max_age_seconds
    )


def _b3_sources_exhausted() -> bool:
    """True when every B3 source has its circuit breaker open."""
    routes = getattr(data_source_manager, "routes", None)
    chain = routes.get(ROUTE_B3) if isinstance(routes, dict) else None
    if not isinstance(chain, (list, tuple)) or not chain:
        return False
    return not any(source.is_available() for source in chain)


@shared_task(ignore_result=True)
def refresh_b3_quotes(force: bool = False) -> dict[str, Any]:
    """Refresh quotes of held B3 stocks and FIIs.

    Args:
        force: refresh even assets updated within ``BRAPI_QUOTE_CACHE_SECONDS``.
    """
    if not cache.add(B3_LOCK_KEY, True, LOCK_SECONDS):
        logger.info("refresh_b3_quotes already running; skipping this run")
        return {"skipped_run": True}

    max_age = int(getattr(settings, "BRAPI_QUOTE_CACHE_SECONDS", 900))
    result = {"updated": 0, "skipped": 0, "failed": 0, "stopped_early": False}
    try:
        assets = (
            _held_assets()
            .filter(
                Q(exchange=Asset.EXCHANGE_B3) | Q(asset_type=Asset.ASSET_FII)
            )
            .exclude(asset_type=Asset.ASSET_TESOURO)
        )
        for asset in assets.order_by("symbol"):
            if not force and _is_fresh(asset, max_age):
                result["skipped"] += 1
                continue
            if _b3_sources_exhausted():
                logger.warning(
                    "B3 price sources unavailable (rate limited or failing); "
                    "stopping refresh until the next run"
                )
                result["stopped_early"] = True
                break
            try:
                price = data_source_manager.get_current_price(
                    asset.pricing_symbol
                )
            except DataSourceError as exc:
                logger.warning(
                    f"B3 quote for {asset.symbol} failed: {type(exc).__name__}"
                )
                price = None
            if price is None:
                result["failed"] += 1
                continue
            cache.set(_fetched_key(asset), True, max_age)
            asset.update_price_data(
                price=price.current_price,
                previous_close=price.previous_close,
                day_high=price.day_high,
                day_low=price.day_low,
                volume=price.volume,
                market_cap=price.market_cap,
                source=price.source or "b3",
                timestamp=price.last_updated,
            )
            result["updated"] += 1
    finally:
        cache.delete(B3_LOCK_KEY)

    logger.info(f"refresh_b3_quotes: {result}")
    return result


@shared_task(ignore_result=True)
def refresh_tesouro_prices(force: bool = False) -> dict[str, Any]:
    """Refresh unit prices and rates of held Tesouro Direto bonds.

    A quote older than the one already stored is ignored, so re-running the
    task (or a fallback source lagging a day) never moves a price backwards.
    """
    if not cache.add(TESOURO_LOCK_KEY, True, LOCK_SECONDS):
        logger.info(
            "refresh_tesouro_prices already running; skipping this run"
        )
        return {"skipped_run": True}

    result = {"updated": 0, "skipped": 0, "failed": 0, "stopped_early": False}
    try:
        bonds = {
            asset.external_id: asset
            for asset in _held_assets()
            .filter(asset_type=Asset.ASSET_TESOURO)
            .exclude(external_id="")
        }
        if not bonds:
            return result
        try:
            quotes = TesouroAdapter().get_bond_quotes(sorted(bonds))
        except RateLimitError:
            logger.warning(
                "Tesouro prices: rate limited and CSV fallback failed"
            )
            result["stopped_early"] = True
            result["failed"] = len(bonds)
            return result
        except DataSourceError as exc:
            logger.warning(f"Tesouro prices unavailable: {exc}")
            result["failed"] = len(bonds)
            return result

        for slug, asset in bonds.items():
            quote = quotes.get(slug)
            if quote is None or quote.valuation_price is None:
                result["failed"] += 1
                continue
            stamp = datetime.combine(
                quote.base_date, datetime.min.time(), SAO_PAULO
            )
            if (
                not force
                and asset.last_price_update is not None
                and stamp <= asset.last_price_update
            ):
                result["skipped"] += 1
                continue
            metadata = dict(asset.metadata or {})
            metadata["tesouro"] = quote.as_metadata()
            asset.metadata = metadata
            update_fields = ["metadata"]
            if not asset.indexer and quote.indexer:
                asset.indexer = quote.indexer
                update_fields.append("indexer")
            if not asset.maturity_date:
                asset.maturity_date = quote.maturity_date
                update_fields.append("maturity_date")
            asset.save(update_fields=update_fields)
            asset.update_price_data(
                price=quote.valuation_price,
                source=quote.source,
                timestamp=stamp,
            )
            result["updated"] += 1
    finally:
        cache.delete(TESOURO_LOCK_KEY)

    logger.info(f"refresh_tesouro_prices: {result}")
    return result
