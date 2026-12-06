"""Build IRPF engine inputs from the database.

Data sources and conventions (see ``TAX_USAGE.md`` for the user-facing
version):

* Trades come from ``portfolios.Transaction`` (BUY, SELL, SPLIT). Each
  portfolio is treated as one broker/custody account, which is the unit for
  day-trade matching.
* Only Brazilian assets are included: ``currency == "BRL"``, a B3 exchange
  code, or a ``.SA`` ticker. Anything else (US stocks, crypto, foreign
  assets) is out of scope for the IRPF export and is skipped with a warning.
* The asset class comes from ``Asset.metadata["irpf_class"]`` when set
  (``acao``, ``etf``, ``bdr``, ``fii``, ``renda_fixa``); otherwise it is
  inferred from ``asset_type`` and the ticker.
* The payer's CNPJ comes from ``Asset.metadata["cnpj"]``.
* Dividends: ``Transaction`` rows of type DIV (amount = quantity × price),
  unless a ``tax.DividendIncome`` row of type ``br_dividend`` exists for the
  same position and date, which then wins (it can carry the IRRF withheld
  under Lei 15.270/2025). JCP and FII income come from ``DividendIncome``
  rows of type ``jcp`` and ``fii_income``.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

from . import irpf_rules as r
from .irpf_engine import AssetInfo, IncomeEvent, IrpfEngine, Trade

B3_EXCHANGES = {"B3", "BVMF", "BOVESPA", "SAO", "BMFBOVESPA"}
BDR_SUFFIX = re.compile(r"^[A-Z]{4}3[1-59]$")


def is_brazilian(asset) -> bool:
    """Whether an asset belongs in the Brazilian return."""
    currency = (asset.currency or "").upper()
    exchange = (asset.exchange or "").upper()
    symbol = (asset.symbol or "").upper()
    return (
        currency == "BRL" or exchange in B3_EXCHANGES or symbol.endswith(".SA")
    )


def classify_asset(asset) -> str | None:
    """Return the IRPF asset class, or ``None`` if out of scope."""
    metadata = asset.metadata or {}
    explicit = metadata.get("irpf_class")
    if explicit in r.ASSET_CLASSES:
        return explicit
    if not is_brazilian(asset):
        return None
    ticker = (asset.symbol or "").upper().removesuffix(".SA")
    asset_type = (asset.asset_type or "").upper()
    if asset_type == "ETF":
        return r.ASSET_ETF
    if asset_type == "FUND":
        return r.ASSET_FII
    if asset_type == "BOND":
        return r.ASSET_FIXED_INCOME
    if asset_type == "STOCK":
        return r.ASSET_BDR if BDR_SUFFIX.match(ticker) else r.ASSET_STOCK
    return None


def asset_info(asset, asset_class: str) -> AssetInfo:
    """Engine view of an ``assets.Asset``."""
    metadata = asset.metadata or {}
    return AssetInfo(
        key=str(asset.pk),
        symbol=(asset.symbol or "").upper().removesuffix(".SA"),
        name=asset.name or "",
        asset_class=asset_class,
        cnpj=str(metadata.get("cnpj", "") or ""),
    )


class IrpfService:
    """Load a user's data and run the IRPF engine."""

    def __init__(self, user):
        self.user = user
        self.warnings: list[str] = []
        self.assets: dict[str, AssetInfo] = {}
        self._skipped: set[str] = set()

    def _register(self, asset) -> AssetInfo | None:
        key = str(asset.pk)
        if key in self.assets:
            return self.assets[key]
        if key in self._skipped:
            return None
        asset_class = classify_asset(asset)
        if asset_class is None:
            self._skipped.add(key)
            self.warnings.append(
                f"{asset.symbol}: fora do escopo do IRPF (não é ativo "
                "brasileiro ou o tipo não é suportado); ignorado."
            )
            return None
        info = asset_info(asset, asset_class)
        self.assets[key] = info
        return info

    def load(self, year: int):
        """Return ``(trades, incomes)`` for the engine."""
        from personal_finance.portfolios.models import Transaction

        from .models import DividendIncome

        end = date(year, 12, 31)
        trades: list[Trade] = []
        incomes: list[IncomeEvent] = []

        br_dividends = {}
        for row in (
            DividendIncome.objects.filter(
                user=self.user,
                payment_date__year=year,
                dividend_type__in=("br_dividend", "jcp", "fii_income"),
            )
            .select_related("position__asset")
            .order_by("payment_date", "pk")
        ):
            info = self._register(row.position.asset)
            if info is None:
                continue
            kind = {
                "br_dividend": r.INCOME_DIVIDEND,
                "jcp": r.INCOME_JCP,
                "fii_income": r.INCOME_FII,
            }[row.dividend_type]
            if kind == r.INCOME_DIVIDEND:
                br_dividends[(row.position_id, row.payment_date)] = True
            incomes.append(
                IncomeEvent(
                    payment_date=row.payment_date,
                    asset_key=info.key,
                    kind=kind,
                    gross=Decimal(row.total_amount),
                    irrf=Decimal(row.tax_withheld or 0),
                )
            )

        types = Transaction.TransactionType
        queryset = (
            Transaction.objects.filter(
                position__portfolio__user=self.user,
                transaction_date__lte=end,
            )
            .select_related("position__asset", "position__portfolio")
            .order_by("transaction_date", "created", "pk")
        )
        for tx in queryset:
            info = self._register(tx.position.asset)
            if info is None:
                continue
            broker = str(tx.position.portfolio_id)
            quantity = Decimal(tx.quantity)
            price = Decimal(tx.price)
            fees = Decimal(tx.fees or 0)
            if tx.transaction_type in (types.BUY, types.SELL):
                trades.append(
                    Trade(
                        trade_date=tx.transaction_date,
                        asset_key=info.key,
                        broker=broker,
                        side=(
                            "buy"
                            if tx.transaction_type == types.BUY
                            else "sell"
                        ),
                        quantity=quantity,
                        price=price,
                        fees=fees,
                    )
                )
            elif tx.transaction_type == types.SPLIT:
                trades.append(
                    Trade(
                        trade_date=tx.transaction_date,
                        asset_key=info.key,
                        broker=broker,
                        side="split",
                        quantity=quantity,
                    )
                )
            elif tx.transaction_type == types.DIVIDEND:
                if tx.transaction_date.year != year:
                    continue
                if (tx.position_id, tx.transaction_date) in br_dividends:
                    continue
                kind = (
                    r.INCOME_FII
                    if info.asset_class == r.ASSET_FII
                    else r.INCOME_DIVIDEND
                )
                incomes.append(
                    IncomeEvent(
                        payment_date=tx.transaction_date,
                        asset_key=info.key,
                        kind=kind,
                        gross=quantity * price,
                    )
                )
            else:
                self.warnings.append(
                    f"{tx.transaction_date.isoformat()}: evento "
                    f"{tx.transaction_type} em {info.symbol} não é tratado "
                    "automaticamente; ajuste o custo médio manualmente."
                )
        return trades, incomes

    def build_payload(self, year: int) -> dict:
        """Load the data and return the engine payload."""
        r.rules_for(year)  # fail fast on an unverified year
        trades, incomes = self.load(year)
        engine = IrpfEngine(year, self.assets, trades, incomes)
        payload = engine.run()
        payload["meta"]["warnings"] = (
            self.warnings + payload["meta"]["warnings"]
        )
        return payload
