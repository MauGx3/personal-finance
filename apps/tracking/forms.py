from decimal import Decimal

from django import forms

from apps.assets.models import Asset, Exchange, normalize_ticker

from .models import HUNDRED, PERCENT_CONDITIONS, SMALLEST, Condition, PriceAlert, WatchedAsset
from .services import default_reference_price


def _price_field(label: str, required: bool = False) -> forms.DecimalField:
    return forms.DecimalField(
        label=label, required=required, min_value=SMALLEST, max_digits=20, decimal_places=8
    )


class TickerForm(forms.Form):
    """An asset entered by ticker. The asset is created only when the whole form is valid."""

    ticker = forms.CharField(max_length=20, help_text="For example PETR4, HGLG11 or AAPL.")
    exchange = forms.ChoiceField(choices=Exchange.choices, initial=Exchange.B3)

    def clean_ticker(self) -> str:
        ticker = self.cleaned_data["ticker"].strip().upper()
        Asset.ticker.field.run_validators(ticker)
        return ticker

    def existing_asset(self) -> Asset | None:
        exchange = self.cleaned_data["exchange"]
        ticker = normalize_ticker(self.cleaned_data["ticker"], exchange)
        return Asset.objects.filter(ticker=ticker, exchange=exchange).first()

    def get_asset(self) -> Asset:
        asset, _ = Asset.get_or_create_for_ticker(
            self.cleaned_data["ticker"], self.cleaned_data["exchange"]
        )
        return asset


class WatchForm(TickerForm):
    target_buy = _price_field("Buy at or below")
    target_sell = _price_field("Sell at or above")
    notes = forms.CharField(max_length=200, required=False)

    def __init__(self, *args, **kwargs):
        # Both forms share a page: distinct ids keep each label tied to its own field.
        kwargs.setdefault("auto_id", "watch_%s")
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned = super().clean()
        buy, sell = cleaned.get("target_buy"), cleaned.get("target_sell")
        if buy and sell and buy >= sell:
            self.add_error("target_sell", "Must be above the buy target.")
        return cleaned

    def save(self, user) -> WatchedAsset:
        """Add the asset to the watchlist, or update its targets if already there."""
        entry, _ = WatchedAsset.objects.update_or_create(
            user=user,
            asset=self.get_asset(),
            defaults={
                "target_buy": self.cleaned_data["target_buy"],
                "target_sell": self.cleaned_data["target_sell"],
                "notes": self.cleaned_data["notes"],
            },
        )
        return entry


class AlertForm(TickerForm):
    condition = forms.ChoiceField(choices=Condition.choices)
    threshold = _price_field("Price or percentage", required=True)
    note = forms.CharField(max_length=200, required=False)

    reference_price: Decimal | None = None

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("auto_id", "alert_%s")
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned = super().clean()
        if self.errors:
            return cleaned
        if cleaned["condition"] in PERCENT_CONDITIONS:
            asset = self.existing_asset()
            self.reference_price = default_reference_price(asset) if asset else None
            if self.reference_price is None:
                raise forms.ValidationError(
                    "No stored price for %(ticker)s yet, so there is nothing to measure a "
                    "percentage from. Use “Update prices” first, or set a price alert.",
                    code="no_price",
                    params={"ticker": cleaned["ticker"]},
                )
        if cleaned["condition"] == Condition.FALL_PCT and cleaned["threshold"] >= HUNDRED:
            self.add_error("threshold", "A fall must be less than 100%.")
        return cleaned

    def save(self, user) -> PriceAlert:
        return PriceAlert.objects.create(
            user=user,
            asset=self.get_asset(),
            condition=self.cleaned_data["condition"],
            threshold=self.cleaned_data["threshold"],
            reference_price=self.reference_price,
            note=self.cleaned_data["note"],
        )
