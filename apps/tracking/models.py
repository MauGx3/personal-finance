"""Watchlist and price alerts: following assets you may not hold."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q

from apps.assets.models import Asset

HUNDRED = Decimal("100")
# Smallest positive value the price fields hold (8 decimal places).
SMALLEST = Decimal("0.00000001")


class WatchedAsset(models.Model):
    """An asset on a user's watchlist, with optional price targets."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="watched_assets"
    )
    asset = models.ForeignKey(Asset, on_delete=models.CASCADE, related_name="watchers")
    target_buy = models.DecimalField(
        "buy at or below", max_digits=20, decimal_places=8, null=True, blank=True
    )
    target_sell = models.DecimalField(
        "sell at or above", max_digits=20, decimal_places=8, null=True, blank=True
    )
    notes = models.CharField(max_length=200, blank=True)
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["asset__ticker"]
        constraints = [
            models.UniqueConstraint(fields=["user", "asset"], name="unique_watched_asset_per_user"),
            models.CheckConstraint(
                condition=Q(target_buy__isnull=True) | Q(target_buy__gt=0),
                name="watched_target_buy_positive",
            ),
            models.CheckConstraint(
                condition=Q(target_sell__isnull=True) | Q(target_sell__gt=0),
                name="watched_target_sell_positive",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.asset} (watched)"

    def clean(self) -> None:
        if self.target_buy and self.target_sell and self.target_buy >= self.target_sell:
            raise ValidationError({"target_sell": "Must be above the buy target."})

    def zone(self, price: Decimal | None) -> str:
        """``"buy"`` or ``"sell"`` when the price has reached a target, else ``""``."""
        if price is None:
            return ""
        if self.target_buy is not None and price <= self.target_buy:
            return "buy"
        if self.target_sell is not None and price >= self.target_sell:
            return "sell"
        return ""


class Condition(models.TextChoices):
    ABOVE = "ABOVE", "Price at or above"
    BELOW = "BELOW", "Price at or below"
    RISE_PCT = "RISE_PCT", "Rises by % from reference"
    FALL_PCT = "FALL_PCT", "Falls by % from reference"


PERCENT_CONDITIONS = (Condition.RISE_PCT, Condition.FALL_PCT)
RISING_CONDITIONS = (Condition.ABOVE, Condition.RISE_PCT)


class PriceAlert(models.Model):
    """Fires once when the latest stored close meets the condition; re-arm to reuse."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="price_alerts"
    )
    asset = models.ForeignKey(Asset, on_delete=models.CASCADE, related_name="price_alerts")
    condition = models.CharField(max_length=10, choices=Condition)
    threshold = models.DecimalField(
        max_digits=20,
        decimal_places=8,
        help_text="A price for at-or-above/below alerts, a percentage for rise/fall alerts.",
    )
    reference_price = models.DecimalField(
        max_digits=20,
        decimal_places=8,
        null=True,
        blank=True,
        help_text="Price the percentage is measured from. Defaults to the latest close.",
    )
    note = models.CharField(max_length=200, blank=True)
    is_active = models.BooleanField(default=True)
    triggered_on = models.DateField(null=True, blank=True)
    triggered_price = models.DecimalField(max_digits=20, decimal_places=8, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(condition=Q(threshold__gt=0), name="alert_threshold_positive"),
            models.CheckConstraint(
                # NULL must fail explicitly: a CHECK on ``NULL > 0`` would pass.
                condition=~Q(condition__in=PERCENT_CONDITIONS)
                | Q(reference_price__isnull=False, reference_price__gt=0),
                name="percent_alert_has_reference",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.asset} {self.get_condition_display().lower()} {self.threshold}"

    def clean(self) -> None:
        if self.condition in PERCENT_CONDITIONS and not self.reference_price:
            raise ValidationError(
                {"reference_price": "A percentage alert needs a reference price."}
            )
        if self.condition == Condition.FALL_PCT and self.threshold and self.threshold >= HUNDRED:
            raise ValidationError({"threshold": "A fall must be less than 100%."})

    @property
    def is_percent(self) -> bool:
        return self.condition in PERCENT_CONDITIONS

    @property
    def target_price(self) -> Decimal:
        """The price at which the alert fires."""
        if self.condition == Condition.RISE_PCT:
            return self.reference_price * (1 + self.threshold / HUNDRED)
        if self.condition == Condition.FALL_PCT:
            return self.reference_price * (1 - self.threshold / HUNDRED)
        return self.threshold

    def is_met(self, price: Decimal) -> bool:
        if self.condition in RISING_CONDITIONS:
            return price >= self.target_price
        return price <= self.target_price

    def trigger(self, day: date, price: Decimal) -> None:
        self.is_active = False
        self.triggered_on = day
        self.triggered_price = price
        self.save(update_fields=["is_active", "triggered_on", "triggered_price"])
