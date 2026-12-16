"""Models for B3 provento (dividend, JCP, FII rendimento) tracking.

All amounts are in BRL. No tax rule or rate is encoded here: withholding is
recorded as observed by the owner.
"""

from decimal import ROUND_HALF_UP, Decimal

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


CENT = Decimal("0.01")


def compute_gross(shares: Decimal, amount_per_share: Decimal) -> Decimal:
    """Gross BRL amount for ``shares`` at ``amount_per_share``, to the cent."""
    return (shares * amount_per_share).quantize(CENT, rounding=ROUND_HALF_UP)


class DividendReceipt(models.Model):
    """What one position is entitled to from one provento event.

    Receipts are derived from the event and the position's transactions
    (see ``services.generate_receipts``). Only ``tax_withheld`` is entered
    by hand.
    """

    event = models.ForeignKey(
        ProventoEvent, on_delete=models.CASCADE, related_name="receipts"
    )
    position = models.ForeignKey(
        "portfolios.Position",
        on_delete=models.CASCADE,
        related_name="dividend_receipts",
    )
    shares = models.DecimalField(max_digits=20, decimal_places=8)
    gross_amount = models.DecimalField(
        max_digits=20, decimal_places=2, editable=False
    )
    tax_withheld = models.DecimalField(
        max_digits=20,
        decimal_places=2,
        default=Decimal(0),
        validators=[MinValueValidator(Decimal(0))],
        help_text="Tax withheld at source, as observed (BRL)",
    )
    net_amount = models.DecimalField(
        max_digits=20, decimal_places=2, editable=False
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-event__ex_date"]
        constraints = [
            models.UniqueConstraint(
                fields=["event", "position"],
                name="dividends_unique_receipt",
            )
        ]

    def __str__(self) -> str:
        return f"{self.event} x {self.shares} = {self.gross_amount}"

    def _compute_amounts(self) -> None:
        self.gross_amount = compute_gross(
            self.shares, self.event.amount_per_share
        )
        self.net_amount = self.gross_amount - self.tax_withheld

    def clean(self):
        if self.event_id and self.shares is not None:
            gross = compute_gross(self.shares, self.event.amount_per_share)
            if self.tax_withheld is not None and self.tax_withheld > gross:
                raise ValidationError(
                    {
                        "tax_withheld": "tax_withheld cannot exceed gross amount."
                    }
                )

    def save(self, *args, **kwargs):
        self._compute_amounts()
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            kwargs["update_fields"] = {
                *update_fields,
                "gross_amount",
                "net_amount",
            }
        super().save(*args, **kwargs)
