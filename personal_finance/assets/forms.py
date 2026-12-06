from django import forms

from .models import Asset


class AssetForm(forms.ModelForm):
    """Create/edit an asset.

    For B3 stocks and FIIs set exchange to B3 and use the ticker (PETR4,
    MXRF11). For Tesouro Direto bonds choose the "Tesouro Direto bond" type
    and fill in the bond code (e.g. tesouro-selic-01032031); exchange,
    currency (BRL) and maturity are filled in from it. Validation lives in
    ``Asset.clean()``, shared with the API.
    """

    class Meta:
        model = Asset
        fields = [
            "symbol",
            "name",
            "asset_type",
            "currency",
            "exchange",
            "external_id",
            "maturity_date",
            "indexer",
            "isin",
            "cusip",
            "metadata",
            "is_active",
        ]
        labels = {"external_id": "Tesouro Direto bond code"}
        help_texts = {
            "external_id": "Only for Tesouro Direto bonds, e.g. tesouro-selic-01032031.",
            "currency": "Leave blank for B3 and Tesouro assets: BRL is set automatically.",
        }
        widgets = {
            "metadata": forms.Textarea(attrs={"rows": 3}),
            "maturity_date": forms.DateInput(attrs={"type": "date"}),
        }
