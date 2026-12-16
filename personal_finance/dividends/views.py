from django.shortcuts import get_object_or_404
from rest_framework import permissions
from rest_framework import status
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from personal_finance.dividends import services
from personal_finance.dividends.models import DividendReceipt
from personal_finance.dividends.models import ProventoEvent
from personal_finance.dividends.serializers import DividendReceiptSerializer
from personal_finance.dividends.serializers import ProventoEventSerializer
from personal_finance.portfolios.models import Portfolio


def _int_param(request, name):
    value = request.query_params.get(name)
    if value in (None, ""):
        return None
    try:
        return int(value)
    except ValueError:
        return None


class ProventoEventViewSet(viewsets.ReadOnlyModelViewSet):
    """Provento events for assets the user holds or held."""

    serializer_class = ProventoEventSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return (
            ProventoEvent.objects.filter(
                asset__positions__portfolio__user=self.request.user
            )
            .select_related("asset")
            .distinct()
        )


class DividendReceiptViewSet(viewsets.ReadOnlyModelViewSet):
    """The user's dividend receipts, with a yearly summary."""

    serializer_class = DividendReceiptSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = DividendReceipt.objects.filter(
            position__portfolio__user=self.request.user
        ).select_related("event__asset", "position__portfolio")
        portfolio = _int_param(self.request, "portfolio")
        if portfolio is not None:
            queryset = queryset.filter(position__portfolio_id=portfolio)
        year = _int_param(self.request, "year")
        if year is not None:
            queryset = queryset.filter(event__payment_date__year=year)
        return queryset

    @action(detail=False, methods=["get"])
    def summary(self, request):
        year = _int_param(request, "year")
        if year is None:
            return Response(
                {"detail": "year is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        portfolio = None
        if request.query_params.get("portfolio"):
            portfolio = get_object_or_404(
                Portfolio,
                pk=_int_param(request, "portfolio") or 0,
                user=request.user,
            )
        data = services.summarize(request.user, year, portfolio=portfolio)
        return Response(_stringify(data))


def _stringify(data: dict) -> dict:
    """Render Decimals as two-decimal strings (DRF would make them floats)."""
    money = ("gross_total", "tax_withheld_total", "net_total")
    result = dict(data)
    for key in money:
        result[key] = str(data[key])
    result["by_type"] = {
        key: str(value) for key, value in data["by_type"].items()
    }
    result["by_month"] = [
        {
            "month": row["month"],
            "gross": str(row["gross"]),
            "net": str(row["net"]),
        }
        for row in data["by_month"]
    ]
    return result
