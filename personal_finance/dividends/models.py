"""Models for B3 provento (dividend, JCP, FII rendimento) tracking.

All amounts are in BRL. No tax rule or rate is encoded here: withholding is
recorded as observed by the owner.
"""

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models


class ProventoEvent(models.Model):
    """A cash provento announced for one asset (global, not per user)."""

    class ProventoType(models.TextChoices):
        DIVIDENDO = "DIVIDENDO", "Dividendo"
        JCP = "JCP", "Juros sobre capital próprio"
        RENDIMENTO = "RENDIMENTO", "Rendimento (FII)"
        OUTRO = "OUTRO", "Outro"

    class Source(models.TextChoices):
        MANUAL = "MANUAL", "Manual"
        CSV = "CSV", "CSV import"

    asset = models.ForeignKey(
        "assets.Asset",
        on_delete=models.CASCADE,
        related_name="provento_events",
    )
    provento_type = models.CharField(
        max_length=12, choices=ProventoType.choices
    )
    amount_per_share = models.DecimalField(
        max_digits=20,
        decimal_places=10,
        validators=[MinValueValidator(Decimal("0.0000000001"))],
        help_text="Gross cash amount per share/unit, in BRL",
    )
    ex_date = models.DateField(
        help_text="First day the asset trades without the right"
    )
    record_date = models.DateField(
        null=True,
        blank=True,
        help_text="Data-com (last day with the right); display only",
    )
    payment_date = models.DateField(null=True, blank=True)
    source = models.CharField(
        max_length=10, choices=Source.choices, default=Source.MANUAL
    )
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-ex_date"]
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "asset",
                    "provento_type",
                    "ex_date",
                    "amount_per_share",
                ],
                name="dividends_unique_event",
            )
        ]

    def __str__(self) -> str:
        return (
            f"{self.asset.symbol} {self.provento_type} "
            f"{self.amount_per_share} ex {self.ex_date}"
        )

    def clean(self):
        errors = {}
        if (
            self.record_date
            and self.ex_date
            and self.record_date >= self.ex_date
        ):
            errors["record_date"] = "record_date must be before ex_date."
        if (
            self.payment_date
            and self.ex_date
            and self.payment_date < self.ex_date
        ):
            errors["payment_date"] = "payment_date must not be before ex_date."
        if self.asset_id:
            currency = (self.asset.currency or "").upper()
            if currency and currency != "BRL":
                errors["asset"] = "Only BRL assets can have proventos."
        if errors:
            raise ValidationError(errors)
