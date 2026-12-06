"""Brazilian assets through the asset API and form."""

from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient

from personal_finance.assets.forms import AssetForm
from personal_finance.assets.models import Asset
from personal_finance.data_sources.services import PriceData
from personal_finance.data_sources.tesouro_adapter import TesouroBondQuote

SELIC = "tesouro-selic-01032031"


@pytest.fixture
def api(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.mark.django_db
class TestCreateViaApi:
    def test_create_b3_stock(self, api):
        response = api.post(
            "/api/assets/",
            {
                "symbol": "petr4",
                "name": "Petrobras PN",
                "asset_type": "STOCK",
                "exchange": "B3",
            },
            format="json",
        )
        assert response.status_code == 201, response.content
        asset = Asset.objects.get(symbol="PETR4")
        assert asset.currency == "BRL"

    def test_rejects_invalid_b3_ticker(self, api):
        response = api.post(
            "/api/assets/",
            {"symbol": "PETROBRAS", "asset_type": "STOCK", "exchange": "B3"},
            format="json",
        )
        assert response.status_code == 400
        assert "symbol" in response.json()

    def test_create_tesouro_bond_from_code(self, api):
        response = api.post(
            "/api/assets/",
            {
                "symbol": "TESOURO-SELIC-01032031",
                "name": "Tesouro Selic 2031",
                "asset_type": "TESOURO_DIRETO",
                "external_id": SELIC,
                "maturity_date": "2031-03-01",
                "indexer": "SELIC",
            },
            format="json",
        )
        assert response.status_code == 201, response.content
        bond = Asset.objects.get(external_id=SELIC)
        assert bond.exchange == "TESOURO_DIRETO"
        assert bond.currency == "BRL"

    def test_tesouro_bond_needs_valid_code(self, api):
        response = api.post(
            "/api/assets/",
            {
                "symbol": "X",
                "asset_type": "TESOURO_DIRETO",
                "external_id": "selic-2031",
                "maturity_date": "2031-03-01",
            },
            format="json",
        )
        assert response.status_code == 400
        assert "external_id" in response.json()

    def test_tesouro_maturity_must_match_code(self, api):
        response = api.post(
            "/api/assets/",
            {
                "symbol": "X",
                "asset_type": "TESOURO_DIRETO",
                "external_id": SELIC,
                "maturity_date": "2030-01-01",
            },
            format="json",
        )
        assert response.status_code == 400
        assert "maturity_date" in response.json()


@pytest.mark.django_db
class TestFilteringAndDetail:
    def test_filter_brazilian_types(self, api):
        Asset.objects.create(symbol="MXRF11", asset_type=Asset.ASSET_FII)
        Asset.objects.create(
            symbol="AAPL", asset_type=Asset.ASSET_STOCK, exchange="NASDAQ"
        )
        body = api.get("/api/assets/?asset_type=FII").json()
        rows = body["results"] if isinstance(body, dict) else body
        assert [a["symbol"] for a in rows] == ["MXRF11"]
        assert rows[0]["currency"] == "BRL"

    def test_stale_flag(self, api, settings):
        settings.TESOURO_STALE_AFTER_DAYS = 4
        bond = Asset.objects.create(
            symbol="B",
            asset_type=Asset.ASSET_TESOURO,
            external_id=SELIC,
            maturity_date=date(2031, 3, 1),
            current_price=Decimal(1),
        )
        Asset.objects.filter(pk=bond.pk).update(
            last_price_update=timezone.now() - timedelta(days=10)
        )
        data = api.get(f"/api/assets/{bond.pk}/").json()
        assert data["is_price_stale"] is True
        Asset.objects.filter(pk=bond.pk).update(
            last_price_update=timezone.now()
        )
        assert (
            api.get(f"/api/assets/{bond.pk}/").json()["is_price_stale"]
            is False
        )


@pytest.mark.django_db
class TestRefreshData:
    def test_refresh_tesouro_uses_bond_code(self, api):
        bond = Asset.objects.create(
            symbol="TESOURO-SELIC-01032031",
            asset_type=Asset.ASSET_TESOURO,
            external_id=SELIC,
            maturity_date=date(2031, 3, 1),
        )
        manager = MagicMock()
        manager.get_current_price.return_value = PriceData(
            symbol=SELIC,
            current_price=Decimal("18925.53"),
            currency="BRL",
            source="brapi",
            metadata={"tesouro": {"sell_rate": "0.09"}},
        )
        manager.get_asset_info.return_value = None
        with patch(
            "personal_finance.assets.api.views.data_source_manager", manager
        ):
            response = api.post(f"/api/assets/{bond.pk}/refresh_data/")
        assert response.status_code == 200, response.content
        manager.get_current_price.assert_called_once_with(SELIC)
        bond.refresh_from_db()
        assert bond.current_price == Decimal("18925.53")
        assert bond.metadata["tesouro"]["sell_rate"] == "0.09"


@pytest.mark.django_db
class TestTesouroPicker:
    def test_lists_bonds(self, api):
        adapter = MagicMock()
        adapter.list_bonds.return_value = [
            TesouroBondQuote(
                slug=SELIC,
                bond_type="Tesouro Selic",
                maturity_date=date(2031, 3, 1),
                base_date=date(2026, 12, 4),
                indexer="SELIC",
                sell_price=Decimal("18925.53"),
                buy_price=Decimal("18944.78"),
                buy_rate=Decimal("0.08"),
                rate_type="spreadOverSelic",
            )
        ]
        with patch(
            "personal_finance.assets.api.views.TesouroAdapter",
            return_value=adapter,
        ):
            response = api.get("/api/assets/tesouro_bonds/")
            api.get(
                "/api/assets/tesouro_bonds/"
            )  # second call served from cache
        assert response.status_code == 200, response.content
        bond = response.json()[0]
        assert bond == {
            "external_id": SELIC,
            "name": "Tesouro Selic 2031",
            "bond_type": "Tesouro Selic",
            "maturity_date": "2031-03-01",
            "indexer": "SELIC",
            "price": "18925.53",
            "buy_price": "18944.78",
            "buy_rate": "0.08",
            "rate_type": "spreadOverSelic",
            "on_sale": True,
            "base_date": "2026-12-04",
        }
        adapter.list_bonds.assert_called_once()

    def test_provider_down(self, api):
        from personal_finance.data_sources.adapter import DataSourceError

        adapter = MagicMock()
        adapter.list_bonds.side_effect = DataSourceError("down")
        with patch(
            "personal_finance.assets.api.views.TesouroAdapter",
            return_value=adapter,
        ):
            response = api.get("/api/assets/tesouro_bonds/")
        assert response.status_code == 503


@pytest.mark.django_db
class TestForm:
    def test_form_validates_b3_ticker(self):
        form = AssetForm(
            data={
                "symbol": "PETROBRAS",
                "asset_type": "STOCK",
                "exchange": "B3",
                "metadata": "{}",
                "is_active": True,
            }
        )
        assert not form.is_valid()
        assert "symbol" in form.errors

    def test_form_exposes_tesouro_fields(self):
        form = AssetForm()
        for field in ("external_id", "maturity_date", "indexer"):
            assert field in form.fields


@pytest.mark.django_db
def test_asset_list_page_shows_brl_price_and_bond_details(user):
    from django.test import Client

    Asset.objects.create(
        symbol="TESOURO-SELIC-01032031",
        asset_type=Asset.ASSET_TESOURO,
        external_id=SELIC,
        maturity_date=date(2031, 3, 1),
        indexer=Asset.INDEXER_SELIC,
        current_price=Decimal("18925.53"),
        last_price_update=timezone.now() - timedelta(days=30),
    )
    client = Client()
    client.force_login(user)
    html = client.get("/assets/").content.decode()
    assert "R$" in html and "18925.53" in html
    assert "maturity 01/03/2031" in html
    assert "stale" in html


@pytest.mark.django_db
def test_tesouro_bonds_requires_login():
    adapter = MagicMock()
    with patch(
        "personal_finance.assets.api.views.TesouroAdapter",
        return_value=adapter,
    ):
        response = APIClient().get("/api/assets/tesouro_bonds/")
    assert response.status_code in (401, 403)
    adapter.list_bonds.assert_not_called()


@pytest.mark.django_db
def test_update_asset_prices_command_prices_bonds_by_code():
    from django.core.management import call_command

    bond = Asset.objects.create(
        symbol="SELIC31",
        asset_type=Asset.ASSET_TESOURO,
        external_id=SELIC,
        maturity_date=date(2031, 3, 1),
    )
    manager = MagicMock()
    manager.get_current_price.return_value = PriceData(
        symbol=SELIC,
        current_price=Decimal("18925.53"),
        currency="BRL",
        source="brapi",
    )
    with patch(
        "personal_finance.assets.management.commands.update_asset_prices.data_source_manager",
        manager,
    ):
        call_command(
            "update_asset_prices",
            "--symbols",
            "SELIC31",
            "--force-update",
            verbosity=0,
        )
    manager.get_current_price.assert_called_with(SELIC)
    bond.refresh_from_db()
    assert bond.current_price == Decimal("18925.53")
