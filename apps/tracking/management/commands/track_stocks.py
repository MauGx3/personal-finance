"""Fetch prices for watched assets and check price alerts."""

from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.data_sources.registry import get_provider
from apps.tracking.services import check_alerts, sync_watched_assets


class Command(BaseCommand):
    help = (
        "Sync daily closes for watched assets that are not held, then check price alerts. "
        "Run it after sync_prices; triggered alerts are printed, so cron mail can deliver them."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--days", type=int, help="Re-fetch this many days instead of resuming.")
        parser.add_argument("--provider", help="Provider name (default: settings.PRICE_PROVIDER).")
        parser.add_argument(
            "--skip-sync", action="store_true", help="Only check alerts against stored prices."
        )

    def handle(self, *args, **options) -> None:
        if not options["skip_sync"]:
            start = None
            if options["days"]:
                start = timezone.localdate() - timedelta(days=options["days"])
            provider = get_provider(options["provider"]) if options["provider"] else None
            report = sync_watched_assets(provider, start=start)
            for symbol, count in report.quotes.items():
                self.stdout.write(f"{symbol}: {count} days")
            for symbol, error in report.errors.items():
                self.stderr.write(self.style.WARNING(f"{symbol}: {error}"))

        triggered = check_alerts()
        for alert in triggered:
            self.stdout.write(
                self.style.WARNING(
                    f"ALERT {alert.asset.ticker} ({alert.user}): "
                    f"{alert.get_condition_display().lower()} {alert.threshold.normalize()}, "
                    f"closed at {alert.triggered_price.normalize()} on {alert.triggered_on}"
                )
            )
        noun = "alert" if len(triggered) == 1 else "alerts"
        self.stdout.write(self.style.SUCCESS(f"{len(triggered)} {noun} triggered."))
