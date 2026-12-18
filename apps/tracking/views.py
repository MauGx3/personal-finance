"""Watchlist page: followed assets, their recent moves, and price alerts."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.data_sources.services import sync_all

from .forms import AlertForm, WatchForm
from .models import PriceAlert, WatchedAsset
from .services import (
    AssetQuote,
    check_alerts,
    latest_quote,
    performance,
    rearm,
    sync_watched_assets,
)


@dataclass
class WatchRow:
    entry: WatchedAsset
    quote: AssetQuote | None
    performance: dict[str, Decimal | None]

    @property
    def zone(self) -> str:
        return self.entry.zone(self.quote.price if self.quote else None)


def _page(request: HttpRequest, watch_form=None, alert_form=None) -> HttpResponse:
    entries = WatchedAsset.objects.filter(user=request.user).select_related("asset")
    rows = [WatchRow(e, latest_quote(e.asset), performance(e.asset)) for e in entries]
    alerts = list(PriceAlert.objects.filter(user=request.user).select_related("asset"))
    context = {
        "rows": rows,
        "active_alerts": [a for a in alerts if a.is_active],
        "triggered_alerts": [a for a in alerts if not a.is_active],
        "watch_form": watch_form or WatchForm(),
        "alert_form": alert_form or AlertForm(),
    }
    return render(request, "tracking/watchlist.html", context)


@login_required
def watchlist(request: HttpRequest) -> HttpResponse:
    return _page(request)


@login_required
@require_POST
def watch_add(request: HttpRequest) -> HttpResponse:
    form = WatchForm(request.POST)
    if not form.is_valid():
        return _page(request, watch_form=form)
    entry = form.save(request.user)
    messages.success(request, f"{entry.asset.ticker} is on your watchlist.")
    return redirect("tracking:watchlist")


@login_required
@require_POST
def watch_remove(request: HttpRequest, pk: int) -> HttpResponse:
    entry = get_object_or_404(WatchedAsset, pk=pk, user=request.user)
    entry.delete()
    messages.success(request, f"{entry.asset.ticker} removed from your watchlist.")
    return redirect("tracking:watchlist")


@login_required
@require_POST
def alert_add(request: HttpRequest) -> HttpResponse:
    form = AlertForm(request.POST)
    if not form.is_valid():
        return _page(request, alert_form=form)
    alert = form.save(request.user)
    messages.success(request, f"Alert set for {alert.asset.ticker}.")
    return redirect("tracking:watchlist")


@login_required
@require_POST
def alert_delete(request: HttpRequest, pk: int) -> HttpResponse:
    get_object_or_404(PriceAlert, pk=pk, user=request.user).delete()
    messages.success(request, "Alert deleted.")
    return redirect("tracking:watchlist")


@login_required
@require_POST
def alert_rearm(request: HttpRequest, pk: int) -> HttpResponse:
    rearm(get_object_or_404(PriceAlert, pk=pk, user=request.user))
    messages.success(request, "Alert re-armed.")
    return redirect("tracking:watchlist")


@login_required
@require_POST
def sync(request: HttpRequest) -> HttpResponse:
    """Update held and watched prices, then check this user's alerts."""
    held, watched = sync_all(), sync_watched_assets()
    failed = sorted({**held.errors, **watched.errors})
    if failed:
        messages.warning(request, f"Prices updated, but these symbols failed: {', '.join(failed)}.")
    else:
        messages.success(request, f"Prices updated ({held.total + watched.total} closes stored).")
    for alert in check_alerts(request.user):
        messages.warning(
            request,
            f"Alert: {alert.asset.ticker} {alert.get_condition_display().lower()} "
            f"{alert.threshold.normalize()} — closed at {alert.triggered_price.normalize()} "
            f"on {alert.triggered_on:%d/%m/%Y}.",
        )
    return redirect("tracking:watchlist")
