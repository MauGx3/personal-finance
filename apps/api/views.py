"""REST API. Every endpoint is scoped to the authenticated user's data."""

from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from apps.assets.models import Asset
from apps.core.money import quantize_money
from apps.portfolios.models import Holding, Portfolio, Transaction
from apps.portfolios.services.valuation import snapshot
from apps.tracking.models import PriceAlert, WatchedAsset
from apps.tracking.services import check_alerts, latest_quote, performance, rearm, year_range

from .serializers import (
    AssetSerializer,
    HoldingSerializer,
    PortfolioSerializer,
    PriceAlertSerializer,
    TransactionSerializer,
    WatchedAssetSerializer,
)


def _money(value):
    return None if value is None else str(quantize_money(value))


def _pct(value):
    return None if value is None else str(value)


class AssetViewSet(
    mixins.CreateModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    mixins.ListModelMixin,
    viewsets.GenericViewSet,
):
    """The shared asset catalog. Assets are never deleted, only deactivated."""

    queryset = Asset.objects.all()
    serializer_class = AssetSerializer
    filterset_fields = ["exchange", "asset_class", "currency", "is_active"]
    search_fields = ["ticker", "name", "isin"]

    @action(detail=True)
    def quote(self, request, pk=None):
        """Latest stored close, day change, 52-week range and trailing performance."""
        asset = self.get_object()
        latest = latest_quote(asset)
        span = year_range(asset) or (None, None)
        return Response(
            {
                "ticker": asset.ticker,
                "currency": asset.currency,
                "price": _money(latest.price) if latest else None,
                "day": latest.day if latest else None,
                "previous_close": _money(latest.previous_close) if latest else None,
                "change": _money(latest.change) if latest else None,
                "change_pct": _pct(latest.change_pct) if latest else None,
                "year_low": _money(span[0]),
                "year_high": _money(span[1]),
                "performance": {label: _pct(v) for label, v in performance(asset).items()},
            }
        )


class PortfolioViewSet(viewsets.ModelViewSet):
    serializer_class = PortfolioSerializer
    queryset = Portfolio.objects.none()  # for schema generation; see get_queryset

    def get_queryset(self):
        return Portfolio.objects.filter(user=self.request.user)

    def perform_create(self, serializer) -> None:
        serializer.save(user=self.request.user)

    @action(detail=True)
    def valuation(self, request, pk=None):
        """Holdings valued at the latest stored prices, in the base currency."""
        result = snapshot([self.get_object()])
        return Response(
            {
                "base_currency": result.base_currency,
                "as_of": result.as_of,
                "total_value": _money(result.total_value),
                "total_cost": _money(result.total_cost),
                "unrealized_gain": _money(result.unrealized_gain),
                "realized_gain": _money(result.realized_gain),
                "income": _money(result.income),
                "unpriced": result.unpriced,
                "missing_fx": result.missing_fx,
                "positions": [
                    {
                        "ticker": row.asset.ticker,
                        "currency": row.asset.currency,
                        "quantity": str(row.quantity.normalize()),
                        "average_price": _money(row.average_price),
                        "price": _money(row.price),
                        "price_day": row.price_day,
                        "value": _money(row.value),
                        "value_base": _money(row.value_base),
                        "gain": _money(row.gain),
                        "weight_pct": _money(row.weight),
                    }
                    for row in result.rows
                ],
            }
        )


class TransactionViewSet(viewsets.ModelViewSet):
    serializer_class = TransactionSerializer
    queryset = Transaction.objects.none()  # for schema generation; see get_queryset
    filterset_fields = ["portfolio", "asset", "kind", "trade_date"]
    ordering_fields = ["trade_date", "id"]

    def get_queryset(self):
        return Transaction.objects.filter(portfolio__user=self.request.user).select_related("asset")

    def get_serializer(self, *args, **kwargs):
        try:
            return super().get_serializer(*args, **kwargs)
        except DjangoValidationError as exc:  # pragma: no cover - defensive
            raise ValidationError(exc.message_dict) from exc


class HoldingViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = HoldingSerializer
    queryset = Holding.objects.none()  # for schema generation; see get_queryset
    filterset_fields = ["portfolio", "asset"]

    def get_queryset(self):
        return Holding.objects.filter(portfolio__user=self.request.user).select_related("asset")


class WatchedAssetViewSet(viewsets.ModelViewSet):
    """The user's watchlist; each entry carries its latest close and target zone."""

    serializer_class = WatchedAssetSerializer
    queryset = WatchedAsset.objects.none()  # for schema generation; see get_queryset
    filterset_fields = ["asset"]

    def get_queryset(self):
        return WatchedAsset.objects.filter(user=self.request.user).select_related("asset")

    def perform_create(self, serializer) -> None:
        serializer.save(user=self.request.user)


class PriceAlertViewSet(viewsets.ModelViewSet):
    """Price alerts. They fire once against the latest stored close; re-arm to reuse."""

    serializer_class = PriceAlertSerializer
    queryset = PriceAlert.objects.none()  # for schema generation; see get_queryset
    filterset_fields = ["asset", "condition", "is_active"]

    def get_queryset(self):
        return PriceAlert.objects.filter(user=self.request.user).select_related("asset")

    def perform_create(self, serializer) -> None:
        serializer.save(user=self.request.user)

    @action(detail=False, methods=["post"], url_path="check")
    def check_now(self, request):
        """Check the user's active alerts against stored prices; return those triggered."""
        triggered = check_alerts(request.user)
        return Response({"triggered": self.get_serializer(triggered, many=True).data})

    @action(detail=True, methods=["post"])
    def rearm(self, request, pk=None):
        """Make a triggered alert active again (percentages restart from the latest close)."""
        return Response(self.get_serializer(rearm(self.get_object())).data)
