from django.contrib import admin

from personal_finance.dividends.models import DividendReceipt
from personal_finance.dividends.models import ProventoEvent
from personal_finance.dividends.services import generate_receipts


@admin.register(ProventoEvent)
class ProventoEventAdmin(admin.ModelAdmin):
    list_display = (
        "asset",
        "provento_type",
        "amount_per_share",
        "ex_date",
        "record_date",
        "payment_date",
        "source",
    )
    list_filter = ("provento_type", "source")
    search_fields = ("asset__symbol",)
    date_hierarchy = "ex_date"
    raw_id_fields = ("asset",)
    actions = ("regenerate_receipts",)

    @admin.action(description="Regenerate receipts for selected events")
    def regenerate_receipts(self, request, queryset):
        created = updated = deleted = skipped = 0
        for event in queryset.select_related("asset"):
            report = generate_receipts(event)
            created += report.created
            updated += report.updated
            deleted += report.deleted
            skipped += len(report.messages)
        self.message_user(
            request,
            f"Receipts: created={created} updated={updated} "
            f"deleted={deleted}; messages={skipped}",
        )


@admin.register(DividendReceipt)
class DividendReceiptAdmin(admin.ModelAdmin):
    list_display = (
        "event",
        "position",
        "shares",
        "gross_amount",
        "tax_withheld",
        "net_amount",
    )
    list_filter = ("event__provento_type",)
    search_fields = ("event__asset__symbol",)
    fields = (
        "event",
        "position",
        "shares",
        "gross_amount",
        "tax_withheld",
        "net_amount",
    )
    readonly_fields = (
        "event",
        "position",
        "shares",
        "gross_amount",
        "net_amount",
    )

    def has_add_permission(self, request):
        return False
