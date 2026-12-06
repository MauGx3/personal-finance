from django.contrib import admin

from . import models


@admin.register(models.Asset)
class AssetAdmin(admin.ModelAdmin):
    list_display = (
        "symbol",
        "name",
        "asset_type",
        "exchange",
        "currency",
        "current_price",
        "last_price_update",
        "is_active",
    )
    search_fields = ("symbol", "name", "isin", "cusip", "external_id")
    list_filter = (
        "asset_type",
        "exchange",
        "currency",
        "indexer",
        "is_active",
    )
    readonly_fields = (
        "current_price",
        "previous_close",
        "day_high",
        "day_low",
        "volume",
        "last_price_update",
        "data_source",
        "created_at",
        "updated_at",
    )
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "symbol",
                    "name",
                    "asset_type",
                    "exchange",
                    "currency",
                    "is_active",
                    "is_tradeable",
                )
            },
        ),
        (
            "Tesouro Direto",
            {
                "fields": ("external_id", "maturity_date", "indexer"),
                "description": "Only for Tesouro Direto bonds. The bond code "
                "is the provider's id, e.g. tesouro-selic-01032031.",
            },
        ),
        (
            "Identifiers and classification",
            {
                "classes": ("collapse",),
                "fields": (
                    "isin",
                    "cusip",
                    "figi",
                    "primary_exchange",
                    "sector",
                    "industry",
                    "metadata",
                ),
            },
        ),
        (
            "Market data (updated automatically)",
            {"fields": readonly_fields},
        ),
    )


@admin.register(models.Portfolio)
class PortfolioAdmin(admin.ModelAdmin):
    list_display = ("name", "user", "is_default")
    search_fields = ("name", "user__username", "user__name")


@admin.register(models.Holding)
class HoldingAdmin(admin.ModelAdmin):
    list_display = ("user", "asset", "portfolio", "quantity", "average_price")
    search_fields = ("user__username", "asset__symbol", "asset__name")
    list_filter = ("currency",)
