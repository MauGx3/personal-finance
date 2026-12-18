"""Stock tracking rules: quotes, performance, watched-asset sync and alerts.

Everything here reads the daily closes stored by ``apps.data_sources``; the
only network access is through :func:`sync_watched_assets`, which reuses
``data_sources.services.sync_asset``.
"""

from __future__ import annotations

import logging
from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Max, Min, Q, QuerySet

from apps.assets.models import Asset
from apps.core.money import CENT
from apps.data_sources.base import PriceProvider, ProviderError
from apps.data_sources.registry import get_provider
from apps.data_sources.services import (
    SyncReport,
    latest_quotes,
    provider_for_exchange,
    sync_asset,
)

from .models import HUNDRED, PriceAlert

logger = logging.getLogger(__name__)

# Trailing periods, in days back from the latest stored close. YTD is added separately.
PERIODS = (("1W", 7), ("1M", 30), ("3M", 91), ("6M", 182))
YEAR = timedelta(days=365)
# A period's base close may be this much older than the period start (weekends,
# holidays). Older than that, the history has a gap and the figure is left out.
BASE_TOLERANCE = timedelta(days=7)


def pct_change(start: Decimal | None, end: Decimal | None) -> Decimal | None:
    """Percentage change from ``start`` to ``end``, to two places; ``None`` if undefined."""
    if not start or end is None:
        return None
    return ((end - start) / start * HUNDRED).quantize(CENT)


@dataclass(frozen=True)
class AssetQuote:
    """The latest stored close and the change from the close before it."""

    price: Decimal
    day: date
    previous_close: Decimal | None = None

    @property
    def change(self) -> Decimal | None:
        return None if self.previous_close is None else self.price - self.previous_close

    @property
    def change_pct(self) -> Decimal | None:
        return pct_change(self.previous_close, self.price)


def latest_quote(asset: Asset) -> AssetQuote | None:
    last_two = list(asset.quotes.order_by("-day")[:2])
    if not last_two:
        return None
    previous = last_two[1].close if len(last_two) > 1 else None
    return AssetQuote(price=last_two[0].close, day=last_two[0].day, previous_close=previous)


def performance(asset: Asset) -> dict[str, Decimal | None]:
    """Percentage change to the latest close over 1W, 1M, 3M, 6M, YTD and 1Y.

    Each period starts from the last close on or before its start day. When
    there is none close enough to the start, the value is ``None``.
    """
    labels = [label for label, _ in PERIODS] + ["YTD", "1Y"]
    latest = asset.quotes.order_by("-day").first()
    if latest is None:
        return dict.fromkeys(labels)

    starts = {label: latest.day - timedelta(days=days) for label, days in PERIODS}
    starts["YTD"] = date(latest.day.year - 1, 12, 31)
    starts["1Y"] = latest.day - YEAR

    window = asset.quotes.filter(day__gte=min(starts.values()) - BASE_TOLERANCE, day__lt=latest.day)
    history = list(window.order_by("day").values_list("day", "close"))
    days = [day for day, _ in history]

    result: dict[str, Decimal | None] = {}
    for label in labels:
        start = starts[label]
        index = bisect_right(days, start) - 1
        if index < 0 or days[index] < start - BASE_TOLERANCE:
            result[label] = None
        else:
            result[label] = pct_change(history[index][1], latest.close)
    return result


def year_range(asset: Asset) -> tuple[Decimal, Decimal] | None:
    """Lowest and highest close in the year up to the latest close."""
    latest_day = asset.quotes.aggregate(last=Max("day"))["last"]
    if latest_day is None:
        return None
    span = asset.quotes.filter(day__gt=latest_day - YEAR).aggregate(
        low=Min("close"), high=Max("close")
    )
    return span["low"], span["high"]


def watched_assets(user=None) -> QuerySet[Asset]:
    """Active assets on a watchlist or with an active alert, optionally for one user."""
    if user is None:
        followed = Q(watchers__isnull=False) | Q(price_alerts__is_active=True)
    else:
        followed = Q(watchers__user=user) | Q(price_alerts__user=user, price_alerts__is_active=True)
    return Asset.objects.filter(followed, is_active=True).distinct()


def sync_watched_assets(
    provider: PriceProvider | None = None, *, start: date | None = None
) -> SyncReport:
    """Fetch closes for followed assets that are not held.

    Held assets are already synced by ``data_sources.services.sync_all``; one
    failing symbol never stops the run. Without an explicit ``provider``,
    assets are routed by exchange the same way ``sync_all`` routes them.
    """
    routed = provider is None
    provider = provider or get_provider()
    by_exchange: dict[str, PriceProvider] = {}
    report = SyncReport()
    for asset in watched_assets().exclude(holdings__quantity__gt=0):
        try:
            asset_provider = (
                provider_for_exchange(asset.exchange, by_exchange) if routed else None
            ) or provider
            report.quotes[asset.ticker] = sync_asset(asset, asset_provider, start)
        except ProviderError as exc:
            logger.warning("Price sync failed for watched %s: %s", asset.ticker, exc)
            report.errors[asset.ticker] = str(exc)
    return report


def check_alerts(user=None) -> list[PriceAlert]:
    """Trigger active alerts met by the latest stored close; return the ones triggered."""
    alerts = PriceAlert.objects.filter(is_active=True).select_related("asset")
    if user is not None:
        alerts = alerts.filter(user=user)
    alerts = list(alerts)
    quotes = latest_quotes({alert.asset_id for alert in alerts})

    triggered = []
    for alert in alerts:
        quote = quotes.get(alert.asset_id)
        if quote is not None and alert.is_met(quote.close):
            alert.trigger(quote.day, quote.close)
            triggered.append(alert)
    return triggered


def default_reference_price(asset: Asset) -> Decimal | None:
    latest = asset.quotes.order_by("-day").first()
    return latest.close if latest else None


def rearm(alert: PriceAlert) -> PriceAlert:
    """Make a triggered alert active again, measuring percentages from the latest close."""
    if alert.is_percent:
        alert.reference_price = default_reference_price(alert.asset) or alert.reference_price
    alert.is_active = True
    alert.triggered_on = None
    alert.triggered_price = None
    alert.save()
    return alert
