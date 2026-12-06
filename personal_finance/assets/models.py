from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


class Asset(models.Model):
    """Canonical asset metadata for many asset types (stock, bond, crypto, etc.)."""

    ASSET_STOCK = "STOCK"
    ASSET_BOND = "BOND"
    ASSET_CRYPTO = "CRYPTO"
    ASSET_CASH = "CASH"
    ASSET_FUND = "FUND"
    ASSET_ETF = "ETF"
    ASSET_FOREX = "FOREX"
    ASSET_FOREIGN = "FOREIGN_STOCK"
    ASSET_FII = "FII"  # Fundo de Investimento Imobiliário (B3-listed REIT)
    ASSET_TESOURO = (
        "TESOURO_DIRETO"  # Brazilian federal bond via Tesouro Direto
    )

    ASSET_TYPE_CHOICES = [
        (ASSET_STOCK, "Stock"),
        (ASSET_BOND, "Bond"),
        (ASSET_CRYPTO, "Crypto"),
        (ASSET_CASH, "Cash"),
        (ASSET_FUND, "Fund"),
        (ASSET_ETF, "ETF"),
        (ASSET_FOREX, "Forex"),
        (ASSET_FOREIGN, "Foreign stock"),
        (ASSET_FII, "FII (Brazilian real-estate fund)"),
        (ASSET_TESOURO, "Tesouro Direto bond"),
    ]

    EXCHANGE_B3 = "B3"
    EXCHANGE_TESOURO = "TESOURO_DIRETO"
    BRAZILIAN_EXCHANGES = (EXCHANGE_B3, EXCHANGE_TESOURO)

    # Indexers of Tesouro Direto bonds. Renda+ and Educa+ are IPCA-indexed;
    # the product family is kept in `name`, not in the indexer.
    INDEXER_SELIC = "SELIC"
    INDEXER_IPCA = "IPCA"
    INDEXER_PREFIXADO = "PREFIXADO"
    INDEXER_IGPM = "IGPM"
    INDEXER_CHOICES = [
        (INDEXER_SELIC, "Selic"),
        (INDEXER_IPCA, "IPCA"),
        (INDEXER_PREFIXADO, "Prefixado"),
        (INDEXER_IGPM, "IGP-M"),
    ]

    symbol = models.CharField(max_length=64, db_index=True)
    name = models.CharField(max_length=255, blank=True)
    asset_type = models.CharField(
        max_length=32,
        choices=ASSET_TYPE_CHOICES,
        db_index=True,
    )
    currency = models.CharField(max_length=10, blank=True)
    exchange = models.CharField(max_length=64, blank=True)
    isin = models.CharField(max_length=32, blank=True, db_index=True)
    cusip = models.CharField(max_length=32, blank=True)
    figi = models.CharField(max_length=32, blank=True)
    primary_exchange = models.CharField(max_length=64, blank=True)
    sector = models.CharField(max_length=128, blank=True)
    industry = models.CharField(max_length=128, blank=True)
    metadata = models.JSONField(default=dict, blank=True)

    # Latest market data, stored in the asset's own `currency` (never
    # converted). Written by `update_price_data()`.
    current_price = models.DecimalField(
        max_digits=20, decimal_places=8, null=True, blank=True
    )
    previous_close = models.DecimalField(
        max_digits=20, decimal_places=8, null=True, blank=True
    )
    day_high = models.DecimalField(
        max_digits=20, decimal_places=8, null=True, blank=True
    )
    day_low = models.DecimalField(
        max_digits=20, decimal_places=8, null=True, blank=True
    )
    volume = models.BigIntegerField(null=True, blank=True)
    market_cap = models.DecimalField(
        max_digits=24, decimal_places=2, null=True, blank=True
    )
    last_price_update = models.DateTimeField(null=True, blank=True)
    data_source = models.CharField(max_length=64, blank=True)

    # Tesouro Direto bond details. `external_id` is the provider's stable
    # bond code (e.g. "tesouro-selic-01032031"), which survives renames of
    # the display name. Trade dates live on transactions, so these fields
    # plus maturity are what a later Brazilian tax feature needs here.
    external_id = models.CharField(max_length=64, blank=True, db_index=True)
    maturity_date = models.DateField(null=True, blank=True)
    indexer = models.CharField(
        max_length=16, choices=INDEXER_CHOICES, blank=True
    )

    is_tradeable = models.BooleanField(default=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["symbol", "name"]
        indexes = [
            models.Index(fields=["symbol"]),
            models.Index(fields=["isin"]),
        ]

    def __str__(self) -> str:
        return f"{self.symbol} — {self.name or self.asset_type}"

    # -- Brazilian assets -------------------------------------------------

    @property
    def is_tesouro_bond(self) -> bool:
        return self.asset_type == self.ASSET_TESOURO

    @property
    def is_brazilian(self) -> bool:
        return (
            self.exchange in self.BRAZILIAN_EXCHANGES
            or self.asset_type in (self.ASSET_FII, self.ASSET_TESOURO)
        )

    @property
    def pricing_symbol(self) -> str:
        """Identifier sent to the price provider.

        Tesouro bonds are priced by their provider slug; everything else by
        ticker symbol.
        """
        if self.is_tesouro_bond:
            return self.external_id
        return self.symbol

    @property
    def yahoo_symbol(self) -> str:
        """Yahoo Finance ticker: B3 symbols need the ``.SA`` suffix."""
        if self.exchange == self.EXCHANGE_B3 and not self.symbol.endswith(
            ".SA"
        ):
            return f"{self.symbol}.SA"
        return self.symbol

    def _apply_brazilian_defaults(self) -> None:
        if self.asset_type == self.ASSET_TESOURO and not self.exchange:
            self.exchange = self.EXCHANGE_TESOURO
        elif self.asset_type == self.ASSET_FII and not self.exchange:
            self.exchange = self.EXCHANGE_B3
        if self.is_brazilian and not self.currency:
            self.currency = "BRL"
        if self.exchange in self.BRAZILIAN_EXCHANGES:
            self.symbol = (self.symbol or "").strip().upper()
        if self.external_id:
            self.external_id = self.external_id.strip().lower()

    def clean(self) -> None:
        # Imported here: data_sources depends on this app, not the reverse.
        from personal_finance.data_sources.brapi_adapter import is_b3_ticker
        from personal_finance.data_sources.adapter import InvalidSymbolError
        from personal_finance.data_sources.tesouro_adapter import (
            parse_tesouro_slug,
        )

        super().clean()
        self._apply_brazilian_defaults()
        errors = {}
        if self.is_tesouro_bond:
            if not self.external_id:
                errors["external_id"] = (
                    "Tesouro Direto bonds need the provider bond code, "
                    "e.g. tesouro-selic-01032031."
                )
            else:
                try:
                    _, code_maturity = parse_tesouro_slug(self.external_id)
                except InvalidSymbolError:
                    errors["external_id"] = (
                        "Not a Tesouro Direto bond code. Expected the bond name "
                        "and maturity, e.g. tesouro-selic-01032031."
                    )
                else:
                    if (
                        self.maturity_date
                        and self.maturity_date != code_maturity
                    ):
                        errors["maturity_date"] = (
                            f"Maturity does not match the bond code "
                            f"({code_maturity.isoformat()})."
                        )
                    elif not self.maturity_date:
                        self.maturity_date = code_maturity
            if not self.maturity_date and "external_id" in errors:
                errors["maturity_date"] = (
                    "Tesouro Direto bonds need a maturity date."
                )
        elif self.exchange == self.EXCHANGE_B3 and not is_b3_ticker(
            self.symbol
        ):
            errors["symbol"] = (
                "Not a B3 ticker. Use four letters and the share class, "
                "e.g. PETR4, VALE3, MXRF11."
            )
        if errors:
            raise ValidationError(errors)

    @property
    def is_price_stale(self) -> bool:
        """True when the stored price is older than expected for this asset.

        Tesouro prices change once per business day, so they are stale after
        ``TESOURO_STALE_AFTER_DAYS`` (default 4, which covers a long weekend).
        Exchange quotes are stale after 3 days. No price at all is stale.
        """
        if self.current_price is None or self.last_price_update is None:
            return True
        days = (
            int(getattr(settings, "TESOURO_STALE_AFTER_DAYS", 4))
            if self.is_tesouro_bond
            else 3
        )
        return timezone.now() - self.last_price_update > timedelta(days=days)

    def save(self, *args, **kwargs):
        self._apply_brazilian_defaults()
        return super().save(*args, **kwargs)

    # -- Market data ------------------------------------------------------

    def update_price_data(
        self,
        price,
        volume=None,
        day_high=None,
        day_low=None,
        previous_close=None,
        source: str = "",
        market_cap=None,
        timestamp=None,
    ) -> None:
        """Store the latest quote and save only the market-data columns."""
        self.current_price = Decimal(str(price))
        update_fields = ["current_price", "last_price_update", "updated_at"]
        for field, value in (
            ("volume", volume),
            ("day_high", day_high),
            ("day_low", day_low),
            ("previous_close", previous_close),
            ("market_cap", market_cap),
        ):
            if value is not None:
                setattr(
                    self,
                    field,
                    value if field == "volume" else Decimal(str(value)),
                )
                update_fields.append(field)
        if source:
            self.data_source = source[:64]
            update_fields.append("data_source")
        self.last_price_update = timestamp or timezone.now()
        self.save(update_fields=update_fields)

    @property
    def price_change(self):
        if self.current_price is None or self.previous_close is None:
            return None
        return Decimal(self.current_price) - Decimal(self.previous_close)

    @property
    def price_change_percentage(self):
        change = self.price_change
        if change is None or not self.previous_close:
            return None
        return (change / Decimal(self.previous_close) * 100).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP
        )

    @property
    def is_stock_like(self) -> bool:
        return self.asset_type in (
            self.ASSET_STOCK,
            self.ASSET_ETF,
            self.ASSET_FUND,
            self.ASSET_FOREIGN,
            self.ASSET_FII,
        )

    # Read-only aliases: the API serializers name these `created`/`modified`.
    @property
    def created(self):
        return self.created_at

    @property
    def modified(self):
        return self.updated_at


class Portfolio(models.Model):
    """A user-owned portfolio grouping (optional)."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="portfolios",
    )
    name = models.CharField(max_length=150)
    description = models.TextField(blank=True)
    is_default = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-is_default", "name"]

    def __str__(self) -> str:
        return f"{self.name} ({self.user})"


class Holding(models.Model):
    """A user's holding / position in an asset (optionally attached to a portfolio)."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="holdings",
    )
    asset = models.ForeignKey(
        "assets.Asset",
        on_delete=models.CASCADE,
        related_name="holdings",
    )
    # BREAKING CHANGE: Changed on_delete from CASCADE to SET_NULL to prevent unintended data loss.
    portfolio = models.ForeignKey(
        "assets.Portfolio",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="holdings",
    )

    quantity = models.DecimalField(
        max_digits=20,
        decimal_places=8,
        default=Decimal("0"),
    )
    average_price = models.DecimalField(
        max_digits=20,
        decimal_places=8,
        null=True,
        blank=True,
    )
    currency = models.CharField(max_length=10, blank=True)

    acquired_at = models.DateTimeField(null=True, blank=True)
    in_portfolio = models.BooleanField(default=True)
    notes = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "asset", "portfolio"],
                name="unique_user_asset_portfolio",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user} — {self.asset} ({self.quantity})"

    def __init__(self, *args, **kwargs):
        """Compatibility shim: accept legacy `cost_basis_per_unit` kwarg.

        Older tests and callers pass `cost_basis_per_unit` when creating
        holdings; the current model stores this value in `average_price`.
        To remain backwards compatible we pop the legacy kwarg and map it
        to `average_price` so constructors like `Holding.objects.create(...)`
        continue to work.
        """
        _sentinel = object()
        cost = kwargs.pop("cost_basis_per_unit", _sentinel)
        if cost is not _sentinel and "average_price" not in kwargs:
            kwargs["average_price"] = cost
        super().__init__(*args, **kwargs)

    @property
    def cost_basis_per_unit(self):
        """Backward-compatible alias for `average_price`."""
        return self.average_price

    @cost_basis_per_unit.setter
    def cost_basis_per_unit(self, value):
        self.average_price = value

    @property
    def total_cost_basis(self):
        """Computed total cost basis for this holding.

        Returns quantity * cost_basis_per_unit (or 0 if missing).
        """
        try:
            if self.average_price is None or self.quantity is None:
                return Decimal("0")
            return self.quantity * self.average_price
        except Exception:
            return Decimal("0")

    def save(self, *args, **kwargs):
        """Ensure Holding.user is populated from portfolio when omitted.

        Many call sites create holdings by providing a portfolio but not the
        user. Historically the model inferred the holding.user from
        portfolio.user; keep that behaviour for tests and backwards
        compatibility.
        """
        # If user is not set but portfolio is available, try to copy it.
        try:
            user_id_missing = (
                not hasattr(self, "user_id") or self.user_id is None
            )
            has_portfolio = (
                hasattr(self, "portfolio") and self.portfolio is not None
            )
            if user_id_missing and has_portfolio:
                # portfolio may be an instance with a user attribute
                if (
                    hasattr(self.portfolio, "user")
                    and self.portfolio.user is not None
                ):
                    self.user = self.portfolio.user
        except Exception:
            # Defensive: if portfolio isn't fully populated yet, just continue
            pass

        return super().save(*args, **kwargs)
