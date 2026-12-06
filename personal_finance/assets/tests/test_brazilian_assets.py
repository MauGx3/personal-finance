"""Brazilian asset support on the Asset model (B3 stocks/FIIs, Tesouro Direto)."""

from datetime import date
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from personal_finance.assets.models import Asset
from personal_finance.assets.serializers import (
    AssetDetailSerializer,
    AssetListSerializer,
    AssetSerializer,
)


@pytest.mark.django_db
class TestBrazilianAssetDefaults:
    def test_b3_stock_defaults_to_brl(self):
        asset = Asset.objects.create(
            symbol="PETR4",
            asset_type=Asset.ASSET_STOCK,
            exchange=Asset.EXCHANGE_B3,
        )
        assert asset.currency == "BRL"
        assert asset.is_brazilian

    def test_fii_defaults_to_b3_and_brl(self):
        asset = Asset.objects.create(
            symbol="mxrf11", asset_type=Asset.ASSET_FII
        )
        assert asset.symbol == "MXRF11"
        assert asset.exchange == Asset.EXCHANGE_B3
        assert asset.currency == "BRL"

    def test_explicit_currency_is_kept(self):
        asset = Asset.objects.create(
            symbol="AAPL34",
            asset_type=Asset.ASSET_STOCK,
            exchange=Asset.EXCHANGE_B3,
            currency="BRL",
        )
        assert asset.currency == "BRL"

    def test_us_stock_untouched(self):
        asset = Asset.objects.create(
            symbol="AAPL", asset_type=Asset.ASSET_STOCK, exchange="NASDAQ"
        )
        assert asset.currency == ""
        assert not asset.is_brazilian

    def test_yahoo_symbol(self):
        b3 = Asset(symbol="VALE3", asset_type=Asset.ASSET_STOCK, exchange="B3")
        us = Asset(
            symbol="AAPL", asset_type=Asset.ASSET_STOCK, exchange="NASDAQ"
        )
        assert b3.yahoo_symbol == "VALE3.SA"
        assert us.yahoo_symbol == "AAPL"


@pytest.mark.django_db
class TestTesouroBond:
    def _bond(self, **overrides):
        fields = {
            "symbol": "TESOURO-SELIC-01032031",
            "name": "Tesouro Selic 2031",
            "asset_type": Asset.ASSET_TESOURO,
            "external_id": "tesouro-selic-01032031",
            "maturity_date": date(2031, 3, 1),
            "indexer": Asset.INDEXER_SELIC,
        }
        fields.update(overrides)
        return Asset(**fields)

    def test_defaults(self):
        bond = self._bond()
        bond.full_clean()
        bond.save()
        assert bond.exchange == Asset.EXCHANGE_TESOURO
        assert bond.currency == "BRL"
        assert bond.is_brazilian
        assert bond.pricing_symbol == "tesouro-selic-01032031"

    def test_requires_slug_and_maturity(self):
        with pytest.raises(ValidationError) as exc:
            self._bond(external_id="", maturity_date=None).full_clean()
        assert "external_id" in exc.value.message_dict
        assert "maturity_date" in exc.value.message_dict

    def test_rejects_unknown_indexer(self):
        with pytest.raises(ValidationError):
            self._bond(indexer="CDI").full_clean()


@pytest.mark.django_db
class TestPriceFields:
    def test_update_price_data(self):
        asset = Asset.objects.create(
            symbol="ITUB4", asset_type=Asset.ASSET_STOCK, exchange="B3"
        )
        asset.update_price_data(
            price=Decimal("34.10"),
            previous_close=Decimal("33.00"),
            day_high=Decimal("34.50"),
            day_low=Decimal("33.80"),
            volume=1000,
            source="brapi",
        )
        asset.refresh_from_db()
        assert asset.current_price == Decimal("34.10")
        assert asset.data_source == "brapi"
        assert asset.last_price_update is not None
        assert asset.price_change == Decimal("1.10")
        assert asset.price_change_percentage == Decimal("3.3333")

    def test_price_change_none_without_previous_close(self):
        asset = Asset(
            symbol="X", asset_type=Asset.ASSET_STOCK, current_price=1
        )
        assert asset.price_change is None
        assert asset.price_change_percentage is None


@pytest.mark.django_db
class TestSerializersLoad:
    """The serializers listed fields the model lacked, so they raised on use."""

    def test_all_asset_serializers_render(self):
        asset = Asset.objects.create(
            symbol="HGLG11",
            asset_type=Asset.ASSET_FII,
            current_price=Decimal(160),
        )
        for serializer_class in (
            AssetSerializer,
            AssetListSerializer,
            AssetDetailSerializer,
        ):
            data = serializer_class(asset).data
            assert data["symbol"] == "HGLG11"
            assert data["currency"] == "BRL"

    def test_detail_exposes_tesouro_fields(self):
        bond = Asset.objects.create(
            symbol="TESOURO-IPCA-15052035",
            asset_type=Asset.ASSET_TESOURO,
            external_id="tesouro-ipca-15052035",
            maturity_date=date(2035, 5, 15),
            indexer=Asset.INDEXER_IPCA,
        )
        data = AssetDetailSerializer(bond).data
        assert data["maturity_date"] == "2035-05-15"
        assert data["indexer"] == "IPCA"
        assert data["external_id"] == "tesouro-ipca-15052035"
