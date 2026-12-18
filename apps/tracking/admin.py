from django.contrib import admin

from .models import PriceAlert, WatchedAsset


@admin.register(WatchedAsset)
class WatchedAssetAdmin(admin.ModelAdmin):
    list_display = ("asset", "user", "target_buy", "target_sell", "added_at")
    search_fields = ("asset__ticker", "notes")
    autocomplete_fields = ("asset",)


@admin.register(PriceAlert)
class PriceAlertAdmin(admin.ModelAdmin):
    list_display = (
        "asset", "user", "condition", "threshold", "reference_price", "is_active", "triggered_on",
    )  # fmt: skip
    list_filter = ("condition", "is_active")
    search_fields = ("asset__ticker", "note")
    autocomplete_fields = ("asset",)
