"""Portfolio management models."""

from decimal import Decimal
from typing import Optional

from django.contrib.auth import get_user_model
from django.core.validators import MinValueValidator
from django.db import models

User = get_user_model()


class TimestampedModel(models.Model):
    """Abstract base class with created and modified timestamp fields."""

    created = models.DateTimeField(auto_now_add=True, verbose_name="created")
    modified = models.DateTimeField(auto_now=True, verbose_name="modified")

    class Meta:
        abstract = True


class Portfolio(TimestampedModel):
    """User portfolio containing multiple positions.

    A portfolio represents a collection of investment positions owned by a user.
    It tracks the overall performance and allocation of investments.
    """

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="portfolios",
        help_text="Portfolio owner",
    )
    name = models.CharField(
        max_length=100, help_text="Display name for the portfolio"
    )
    description = models.TextField(
        blank=True,
        help_text="Optional description of portfolio strategy or purpose",
    )
    is_active = models.BooleanField(
        default=True, help_text="Whether this portfolio is actively tracked"
    )

    class Meta:
        ordering = ["name"]
        unique_together = ["user", "name"]

    def __str__(self) -> str:
        return f"{self.user.username} - {self.name}"

    # -- valuation ------------------------------------------------------
    #
    # Amounts are only added within one currency. A portfolio holding, say,
    # US stocks (USD) and B3 stocks or Tesouro bonds (BRL) has no single
    # total: `total_value` and the returns derived from it are None, and
    # `value_by_currency()` / `cost_basis_by_currency()` give the subtotals.
    # Conversion to a display currency is a presentation concern.

    def _active_positions(self):
        return self.positions.filter(is_active=True).select_related("asset")

    def value_by_currency(self) -> dict[str, Decimal]:
        """Current market value per currency code."""
        totals: dict[str, Decimal] = {}
        for position in self._active_positions():
            totals[position.currency] = (
                totals.get(position.currency, Decimal("0"))
                + position.current_value
            )
        return dict(sorted(totals.items()))

    def cost_basis_by_currency(self) -> dict[str, Decimal]:
        """Amount invested per currency code."""
        totals: dict[str, Decimal] = {}
        for position in self._active_positions():
            totals[position.currency] = (
                totals.get(position.currency, Decimal("0"))
                + position.total_cost_basis
            )
        return dict(sorted(totals.items()))

    @property
    def base_currency(self) -> Optional[str]:
        """The portfolio's currency if all positions share one, else None."""
        currencies = {
            position.currency for position in self._active_positions()
        }
        return currencies.pop() if len(currencies) == 1 else None

    @property
    def is_multi_currency(self) -> bool:
        return len({p.currency for p in self._active_positions()}) > 1

    @staticmethod
    def _single(totals: dict[str, Decimal]) -> Optional[Decimal]:
        if not totals:
            return Decimal("0")
        if len(totals) > 1:
            return None
        return next(iter(totals.values()))

    @property
    def total_value(self) -> Optional[Decimal]:
        """Current market value, or None if positions span several currencies.

        Returns:
            Market value in the portfolio's single currency, ``Decimal("0")``
            for an empty portfolio, or None for a multi-currency portfolio
            (use :meth:`value_by_currency`).
        """
        return self._single(self.value_by_currency())

    @property
    def total_cost_basis(self) -> Optional[Decimal]:
        """Total amount invested, or None for a multi-currency portfolio."""
        return self._single(self.cost_basis_by_currency())

    @property
    def total_return(self) -> Optional[Decimal]:
        """Current value minus cost basis, in the portfolio's currency."""
        value, cost = self.total_value, self.total_cost_basis
        if value is None or cost is None:
            return None
        return value - cost

    @property
    def total_return_percentage(self) -> Optional[Decimal]:
        """Percentage return, or None if cost basis is zero or currencies mix."""
        cost = self.total_cost_basis
        total_return = self.total_return
        if not cost or total_return is None:
            return None
        return (total_return / cost) * 100


class Position(TimestampedModel):
    """Individual investment position within a portfolio.

    Represents a specific asset holding with quantity, cost basis,
    and performance tracking capabilities.
    """

    portfolio = models.ForeignKey(
        Portfolio,
        on_delete=models.CASCADE,
        related_name="positions",
        help_text="Portfolio containing this position",
    )
    asset = models.ForeignKey(
        "assets.Asset",
        on_delete=models.CASCADE,
        related_name="positions",
        help_text="The asset held in this position",
    )
    quantity = models.DecimalField(
        max_digits=20,
        decimal_places=8,
        validators=[MinValueValidator(Decimal("0"))],
        help_text="Number of shares/units held",
    )
    average_cost = models.DecimalField(
        max_digits=20,
        decimal_places=8,
        validators=[MinValueValidator(Decimal("0"))],
        help_text="Average cost per share/unit",
    )
    first_purchase_date = models.DateField(
        help_text="Date of first purchase for this position"
    )
    is_active = models.BooleanField(
        default=True, help_text="Whether this position is currently held"
    )
    notes = models.TextField(
        blank=True, help_text="Optional notes about this position"
    )

    class Meta:
        ordering = ["asset__symbol"]
        unique_together = ["portfolio", "asset"]

    def __str__(self) -> str:
        return f"{self.portfolio.name} - {self.asset.symbol} ({self.quantity})"

    @property
    def currency(self) -> str:
        """Currency of this position: its asset's currency (blank means USD)."""
        return (self.asset.currency or "USD").upper()

    @property
    def total_cost_basis(self) -> Decimal:
        """Calculate total cost basis for this position.

        Returns:
            Total amount invested in this position.
        """
        return self.quantity * self.average_cost

    @property
    def current_value(self) -> Decimal:
        """Calculate current market value of position.

        Returns:
            Current market value based on latest price.
        """
        current_price = self.asset.current_price or Decimal("0")
        return self.quantity * current_price

    @property
    def unrealized_gain_loss(self) -> Decimal:
        """Calculate unrealized gain/loss for position.

        Returns:
            Dollar amount of unrealized gain (positive) or loss (negative).
        """
        return self.current_value - self.total_cost_basis

    @property
    def unrealized_return_percentage(self) -> Optional[Decimal]:
        """Calculate unrealized return percentage.

        Returns:
            Percentage return or None if cost basis is zero.
        """
        if self.total_cost_basis == 0:
            return None
        return (self.unrealized_gain_loss / self.total_cost_basis) * 100

    def update_from_transactions(self):
        """Update position metrics based on transaction history.

        This method recalculates quantity and average cost based on all
        transactions for this position.
        """
        transactions = self.transactions.order_by(
            "transaction_date", "created"
        )

        total_quantity = Decimal("0")
        total_cost = Decimal("0")

        for transaction in transactions:
            if transaction.transaction_type == Transaction.TransactionType.BUY:
                total_quantity += transaction.quantity
                total_cost += (
                    transaction.quantity * transaction.price
                ) + transaction.fees
            elif (
                transaction.transaction_type
                == Transaction.TransactionType.SELL
            ):
                # For sells, reduce quantity but keep weighted average cost
                if total_quantity > 0:
                    # Calculate proportion sold
                    proportion_sold = transaction.quantity / total_quantity
                    total_cost -= total_cost * proportion_sold
                    total_quantity -= transaction.quantity

        if total_quantity > 0:
            self.quantity = total_quantity
            self.average_cost = total_cost / total_quantity
        else:
            self.quantity = Decimal("0")
            self.average_cost = Decimal("0")

        self.save(update_fields=["quantity", "average_cost"])


class Transaction(TimestampedModel):
    """Investment transaction record.

    Tracks all buy/sell transactions for portfolio positions,
    enabling detailed cost basis and performance calculations.
    """

    class TransactionType(models.TextChoices):
        BUY = "BUY", "Buy"
        SELL = "SELL", "Sell"
        DIVIDEND = "DIV", "Dividend"
        SPLIT = "SPLIT", "Stock Split"
        MERGER = "MERGER", "Merger/Acquisition"

    position = models.ForeignKey(
        Position,
        on_delete=models.CASCADE,
        related_name="transactions",
        help_text="Position affected by this transaction",
    )
    transaction_type = models.CharField(
        max_length=10,
        choices=TransactionType.choices,
        help_text="Type of transaction",
    )
    quantity = models.DecimalField(
        max_digits=20,
        decimal_places=8,
        help_text="Number of shares/units in transaction",
    )
    price = models.DecimalField(
        max_digits=20,
        decimal_places=8,
        validators=[MinValueValidator(Decimal("0"))],
        help_text="Price per share/unit",
    )
    fees = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0"),
        validators=[MinValueValidator(Decimal("0"))],
        help_text="Transaction fees and commissions",
    )
    transaction_date = models.DateField(
        help_text="Date the transaction occurred"
    )
    notes = models.TextField(
        blank=True, help_text="Optional transaction notes"
    )

    class Meta:
        ordering = ["-transaction_date", "-created"]

    def __str__(self) -> str:
        return (
            f"{self.transaction_type} {self.quantity} "
            f"{self.position.asset.symbol} @ {self.price} {self.position.currency}"
        )

    @property
    def total_value(self) -> Decimal:
        """Calculate total transaction value including fees.

        Returns:
            Total dollar amount of transaction.
        """
        return (self.quantity * self.price) + self.fees

    def save(self, *args, **kwargs):
        """Override save to update position after transaction."""
        super().save(*args, **kwargs)
        # Only call update if position has the method implemented
        if hasattr(self.position, "update_from_transactions"):
            self.position.update_from_transactions()


class PortfolioSnapshot(TimestampedModel):
    """Historical snapshot of portfolio performance.

    Stores point-in-time portfolio values for performance tracking
    and historical analysis.
    """

    portfolio = models.ForeignKey(
        Portfolio,
        on_delete=models.CASCADE,
        related_name="snapshots",
        help_text="Portfolio being tracked",
    )
    snapshot_date = models.DateField(help_text="Date of the snapshot")
    total_value = models.DecimalField(
        max_digits=20,
        decimal_places=2,
        help_text="Total portfolio value on snapshot date",
    )
    total_cost_basis = models.DecimalField(
        max_digits=20,
        decimal_places=2,
        help_text="Total cost basis on snapshot date",
    )
    cash_balance = models.DecimalField(
        max_digits=20,
        decimal_places=2,
        default=Decimal("0"),
        help_text="Cash balance in portfolio",
    )

    class Meta:
        ordering = ["-snapshot_date"]
        unique_together = ["portfolio", "snapshot_date"]

    def __str__(self) -> str:
        return f"{self.portfolio.name} - {self.snapshot_date} ({self.total_value})"

    @property
    def total_return(self) -> Decimal:
        """Calculate total return for this snapshot.

        Returns:
            Dollar amount of return.
        """
        return self.total_value - self.total_cost_basis

    @property
    def return_percentage(self) -> Optional[Decimal]:
        """Calculate return percentage for this snapshot.

        Returns:
            Percentage return or None if cost basis is zero.
        """
        if self.total_cost_basis == 0:
            return None
        return (self.total_return / self.total_cost_basis) * 100
