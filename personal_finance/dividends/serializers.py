from rest_framework import serializers

from personal_finance.dividends import services
from personal_finance.dividends.models import DividendReceipt
from personal_finance.dividends.models import ProventoEvent


class ProventoEventSerializer(serializers.ModelSerializer):
    asset_symbol = serializers.CharField(source="asset.symbol", read_only=True)

    class Meta:
        model = ProventoEvent
        fields = (
            "id",
            "asset",
            "asset_symbol",
            "provento_type",
            "amount_per_share",
            "ex_date",
            "record_date",
            "payment_date",
            "source",
        )
        read_only_fields = fields


class DividendReceiptSerializer(serializers.ModelSerializer):
    asset_symbol = serializers.CharField(
        source="event.asset.symbol", read_only=True
    )
    provento_type = serializers.CharField(
        source="event.provento_type", read_only=True
    )
    ex_date = serializers.DateField(source="event.ex_date", read_only=True)
    payment_date = serializers.DateField(
        source="event.payment_date", read_only=True
    )
    portfolio = serializers.IntegerField(
        source="position.portfolio_id", read_only=True
    )
    portfolio_name = serializers.CharField(
        source="position.portfolio.name", read_only=True
    )
    status = serializers.SerializerMethodField()

    class Meta:
        model = DividendReceipt
        fields = (
            "id",
            "event",
            "asset_symbol",
            "provento_type",
            "ex_date",
            "payment_date",
            "portfolio",
            "portfolio_name",
            "position",
            "shares",
            "gross_amount",
            "tax_withheld",
            "net_amount",
            "status",
        )
        read_only_fields = fields

    def get_status(self, receipt) -> str:
        paid_on = receipt.event.payment_date
        if paid_on is not None and paid_on <= services.today():
            return "PAID"
        return "EXPECTED"
