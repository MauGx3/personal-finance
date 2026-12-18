"""Dashboard and health check."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from apps.analytics.reports import value_history
from apps.data_sources.services import sync_all
from apps.portfolios.models import Portfolio
from apps.portfolios.services.valuation import snapshot
from apps.tracking.models import PriceAlert


def health(request: HttpRequest) -> JsonResponse:
    return JsonResponse({"status": "ok"})


def selected_portfolios(request: HttpRequest) -> tuple[list[Portfolio], Portfolio | None]:
    """The user's portfolios, narrowed to one when ``?portfolio=<id>`` is given."""
    portfolios = list(Portfolio.objects.filter(user=request.user))
    selected_id = request.GET.get("portfolio")
    if selected_id and selected_id.isdigit():
        selected = get_object_or_404(Portfolio, pk=selected_id, user=request.user)
        return [selected], selected
    return portfolios, None


@login_required
def dashboard(request: HttpRequest) -> HttpResponse:
    portfolios, selected = selected_portfolios(request)
    context = {
        "all_portfolios": Portfolio.objects.filter(user=request.user),
        "selected": selected,
        "snapshot": snapshot(portfolios),
        "history": value_history(portfolios),
        "triggered_alerts": PriceAlert.objects.filter(
            user=request.user, is_active=False, triggered_on__isnull=False
        ).count(),
    }
    return render(request, "core/dashboard.html", context)


@login_required
@require_POST
def sync_prices(request: HttpRequest) -> HttpResponse:
    report = sync_all()
    if report.errors:
        failed = ", ".join(sorted(report.errors))
        messages.warning(request, f"Prices updated, but these symbols failed: {failed}.")
    else:
        messages.success(request, f"Prices updated ({report.total} daily closes stored).")
    # Only follow "next" back to this site; anything else falls back to the dashboard.
    next_url = request.POST.get("next", "")
    if url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(next_url)
    return redirect("core:dashboard")
