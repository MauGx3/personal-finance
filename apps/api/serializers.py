"""REST serializers."""

from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from apps.assets.models import Asset
from apps.portfolios.models import Holding, Portfolio, Transaction
from apps.tracking.models import PERCENT_CONDITIONS, SMALLEST, PriceAlert, WatchedAsset
from apps.tracking.services import default_reference_price, latest_quote


class AssetSerializer(serializers.ModelSerializer):
    quote_symbol = serializers.CharField(read_only=True)

    class Meta:
        model = Asset
        fields = [
            "id", "ticker", "exchange", "name", "asset_class", "currency", "isin",
            "sector", "provider_symbol", "quote_symbol", "is_active",
        ]  # fmt: skip


class PortfolioSerializer(serializers.ModelSerializer):
    class Meta:
        model = Portfolio
        fields = ["id", "name", "description", "is_default", "created_at"]
        read_only_fields = ["created_at"]


class OwnedPortfolioField(serializers.PrimaryKeyRelatedField):
    """Only the requesting user's portfolios are valid targets."""

    def get_queryset(self):
        return Portfolio.objects.filter(user=self.context["request"].user)


class TransactionSerializer(serializers.ModelSerializer):
    portfolio = OwnedPortfolioField()
    ticker = serializers.CharField(source="asset.ticker", read_only=True)
    total = serializers.DecimalField(max_digits=20, decimal_places=2, read_only=True)

    class Meta:
        model = Transaction
        fields = [
            "id", "portfolio", "asset", "ticker", "kind", "trade_date", "quantity", "price",
            "fees", "amount", "total", "currency", "broker", "notes",
        ]  # fmt: skip

    def validate(self, attrs):
        instance = Transaction(**{**self._current_values(), **attrs})
        instance.clean()
        return attrs

    def _current_values(self) -> dict:
        if not self.instance:
            return {}
        return {
            f: getattr(self.instance, f) for f in ("kind", "quantity", "price", "fees", "amount")
        }


class HoldingSerializer(serializers.ModelSerializer):
    ticker = serializers.CharField(source="asset.ticker", read_only=True)
    currency = serializers.CharField(source="asset.currency", read_only=True)
    cost_basis = serializers.DecimalField(max_digits=20, decimal_places=2, read_only=True)

    class Meta:
        model = Holding
        fields = [
            "id", "portfolio", "asset", "ticker", "currency", "quantity", "average_price",
            "cost_basis", "realized_gain", "income", "first_trade", "last_trade", "ledger_error",
        ]  # fmt: skip


_PRICE = serializers.DecimalField(max_digits=20, decimal_places=8)
_PERCENT = serializers.DecimalField(max_digits=12, decimal_places=2)


def _price(value):
    return None if value is None else _PRICE.to_representation(value)


def _percent(value):
    return None if value is None else _PERCENT.to_representation(value)


def _django_errors(exc: DjangoValidationError) -> serializers.ValidationError:
    return serializers.ValidationError(getattr(exc, "message_dict", None) or exc.messages)


class WatchedAssetSerializer(serializers.ModelSerializer):
    """A watchlist entry with its latest close and target zone."""

    ticker = serializers.CharField(source="asset.ticker", read_only=True)
    currency = serializers.CharField(source="asset.currency", read_only=True)

    class Meta:
        model = WatchedAsset
        fields = [
            "id", "asset", "ticker", "currency", "target_buy", "target_sell", "notes", "added_at",
        ]  # fmt: skip
        read_only_fields = ["added_at"]
        extra_kwargs = {
            "target_buy": {"min_value": SMALLEST},
            "target_sell": {"min_value": SMALLEST},
        }

    def validate(self, attrs):
        user = self.context["request"].user
        asset = attrs.get("asset", getattr(self.instance, "asset", None))
        duplicates = WatchedAsset.objects.filter(user=user, asset=asset)
        if self.instance:
            duplicates = duplicates.exclude(pk=self.instance.pk)
        if duplicates.exists():
            raise serializers.ValidationError({"asset": "Already on your watchlist."})
        current = {}
        if self.instance:
            current = {f: getattr(self.instance, f) for f in ("target_buy", "target_sell")}
        try:
            WatchedAsset(**{**current, **attrs}).clean()
        except DjangoValidationError as exc:
            raise _django_errors(exc) from exc
        return attrs

    def to_representation(self, instance):
        data = super().to_representation(instance)
        quote = latest_quote(instance.asset)
        data["price"] = _price(quote.price) if quote else None
        data["day"] = quote.day if quote else None
        data["change_pct"] = _percent(quote.change_pct) if quote else None
        data["zone"] = instance.zone(quote.price if quote else None)
        return data


class PriceAlertSerializer(serializers.ModelSerializer):
    ticker = serializers.CharField(source="asset.ticker", read_only=True)
    target_price = serializers.DecimalField(max_digits=20, decimal_places=2, read_only=True)

    class Meta:
        model = PriceAlert
        fields = [
            "id", "asset", "ticker", "condition", "threshold", "reference_price", "target_price",
            "note", "is_active", "triggered_on", "triggered_price", "created_at",
        ]  # fmt: skip
        read_only_fields = ["is_active", "triggered_on", "triggered_price", "created_at"]
        extra_kwargs = {
            "threshold": {"min_value": SMALLEST},
            "reference_price": {"min_value": SMALLEST},
        }

    def validate(self, attrs):
        current = {}
        if self.instance:
            current = {
                f: getattr(self.instance, f)
                for f in ("asset", "condition", "threshold", "reference_price")
            }
        merged = {**current, **attrs}
        if merged.get("condition") in PERCENT_CONDITIONS and not merged.get("reference_price"):
            reference = default_reference_price(merged["asset"])
            if reference is None:
                raise serializers.ValidationError(
                    {"reference_price": "No stored price for this asset; give one explicitly."}
                )
            attrs["reference_price"] = merged["reference_price"] = reference
        try:
            PriceAlert(**merged).clean()
        except DjangoValidationError as exc:
            raise _django_errors(exc) from exc
        return attrs
