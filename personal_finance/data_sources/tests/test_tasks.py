"""Scheduled refresh of B3 quotes and Tesouro Direto prices."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from django.core.cache import cache
from django.utils import timezone as dj_timezone

from personal_finance.assets.models import Asset, Holding
from personal_finance.data_sources import tasks
from personal_finance.data_sources.adapter import (
    DataSourceError,
    RateLimitError,
)
from personal_finance.data_sources.services import PriceData
from personal_finance.data_sources.tesouro_adapter import TesouroBondQuote

SELIC = "tesouro-selic-01032031"


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


def _held(user, **fields):
    asset = Asset.objects.create(**fields)
    Holding.objects.create(user=user, asset=asset, quantity=Decimal(10))
    return asset


def _price(symbol, price, source="brapi"):
    return PriceData(
        symbol=symbol,
        current_price=Decimal(price),
        previous_close=Decimal(price) - 1,
        day_high=Decimal(price) + 1,
        day_low=Decimal(price) - 2,
        volume=100,
        currency="BRL",
        last_updated=datetime(2026, 12, 4, 20, 7, tzinfo=UTC),
        source=source,
    )


def _bond_quote(base_day=date(2026, 12, 4), price="18925.53"):
    return TesouroBondQuote(
        slug=SELIC,
        bond_type="Tesouro Selic",
        maturity_date=date(2031, 3, 1),
        base_date=base_day,
        indexer="SELIC",
        sell_price=Decimal(price),
        buy_price=Decimal("18944.78"),
        sell_rate=Decimal("0.09"),
        buy_rate=Decimal("0.08"),
        rate_type="spreadOverSelic",
    )


@pytest.mark.django_db
class TestRefreshB3Quotes:
    def test_updates_held_b3_assets_only(self, user):
        petr = _held(
            user, symbol="PETR4", asset_type=Asset.ASSET_STOCK, exchange="B3"
        )
        _held(
            user,
            symbol="AAPL",
            asset_type=Asset.ASSET_STOCK,
            exchange="NASDAQ",
        )
        Asset.objects.create(
            symbol="VALE3", asset_type=Asset.ASSET_STOCK, exchange="B3"
        )
        manager = MagicMock()
        manager.get_current_price.side_effect = lambda s: _price(s, "37.85")
        with patch.object(tasks, "data_source_manager", manager):
            result = tasks.refresh_b3_quotes()
        assert [
            c.args[0] for c in manager.get_current_price.call_args_list
        ] == ["PETR4"]
        petr.refresh_from_db()
        assert petr.current_price == Decimal("37.85")
        assert petr.previous_close == Decimal("36.85")
        assert petr.data_source == "brapi"
        assert petr.currency == "BRL"
        assert result == {
            "updated": 1,
            "skipped": 0,
            "failed": 0,
            "stopped_early": False,
        }

    def test_skips_recently_updated(self, user):
        asset = _held(
            user, symbol="PETR4", asset_type=Asset.ASSET_STOCK, exchange="B3"
        )
        asset.update_price_data(price=Decimal(37), source="brapi")
        manager = MagicMock()
        with patch.object(tasks, "data_source_manager", manager):
            result = tasks.refresh_b3_quotes()
        manager.get_current_price.assert_not_called()
        assert result["skipped"] == 1

    def test_force_ignores_freshness(self, user):
        asset = _held(
            user, symbol="PETR4", asset_type=Asset.ASSET_STOCK, exchange="B3"
        )
        asset.update_price_data(price=Decimal(37), source="brapi")
        manager = MagicMock()
        manager.get_current_price.return_value = _price("PETR4", "38")
        with patch.object(tasks, "data_source_manager", manager):
            assert tasks.refresh_b3_quotes(force=True)["updated"] == 1

    def test_missing_price_counts_as_failed_and_keeps_old_value(self, user):
        asset = _held(
            user, symbol="PETR4", asset_type=Asset.ASSET_STOCK, exchange="B3"
        )
        Asset.objects.filter(pk=asset.pk).update(
            current_price=Decimal(30),
            last_price_update=dj_timezone.now() - timedelta(days=1),
        )
        manager = MagicMock()
        manager.get_current_price.return_value = None
        with patch.object(tasks, "data_source_manager", manager):
            result = tasks.refresh_b3_quotes()
        asset.refresh_from_db()
        assert asset.current_price == Decimal(30)
        assert result["failed"] == 1

    def test_stops_when_every_b3_source_is_exhausted(self, user):
        for ticker in ("PETR4", "VALE3", "ITUB4"):
            _held(
                user,
                symbol=ticker,
                asset_type=Asset.ASSET_STOCK,
                exchange="B3",
            )
        manager = MagicMock()
        manager.get_current_price.return_value = None
        manager.routes = {
            "b3": [MagicMock(is_available=MagicMock(return_value=False))]
        }
        with patch.object(tasks, "data_source_manager", manager):
            result = tasks.refresh_b3_quotes()
        manager.get_current_price.assert_not_called()
        assert result["stopped_early"] is True

    def test_includes_fiis(self, user):
        fii = _held(user, symbol="MXRF11", asset_type=Asset.ASSET_FII)
        manager = MagicMock()
        manager.get_current_price.return_value = _price("MXRF11", "9.73")
        with patch.object(tasks, "data_source_manager", manager):
            tasks.refresh_b3_quotes()
        fii.refresh_from_db()
        assert fii.current_price == Decimal("9.73")

    def test_overlapping_run_is_skipped(self, user):
        _held(
            user, symbol="PETR4", asset_type=Asset.ASSET_STOCK, exchange="B3"
        )
        cache.add(tasks.B3_LOCK_KEY, True, 60)
        manager = MagicMock()
        with patch.object(tasks, "data_source_manager", manager):
            assert tasks.refresh_b3_quotes() == {"skipped_run": True}
        manager.get_current_price.assert_not_called()


@pytest.mark.django_db
class TestRefreshTesouro:
    def _bond(self, user):
        return _held(
            user,
            symbol="TESOURO-SELIC-01032031",
            name="Tesouro Selic 2031",
            asset_type=Asset.ASSET_TESOURO,
            external_id=SELIC,
            maturity_date=date(2031, 3, 1),
        )

    def test_updates_price_and_rates(self, user):
        bond = self._bond(user)
        adapter = MagicMock()
        adapter.get_bond_quotes.return_value = {SELIC: _bond_quote()}
        with patch.object(tasks, "TesouroAdapter", return_value=adapter):
            result = tasks.refresh_tesouro_prices()
        adapter.get_bond_quotes.assert_called_once_with([SELIC])
        bond.refresh_from_db()
        assert bond.current_price == Decimal("18925.53")
        assert bond.indexer == Asset.INDEXER_SELIC  # filled from provider
        assert bond.metadata["tesouro"]["sell_rate"] == "0.09"
        assert bond.metadata["tesouro"]["rate_type"] == "spreadOverSelic"
        assert bond.last_price_update.date() == date(2026, 12, 4)
        assert result["updated"] == 1

    def test_does_not_go_back_in_time(self, user):
        bond = self._bond(user)
        adapter = MagicMock()
        adapter.get_bond_quotes.return_value = {SELIC: _bond_quote()}
        with patch.object(tasks, "TesouroAdapter", return_value=adapter):
            tasks.refresh_tesouro_prices()
            adapter.get_bond_quotes.return_value = {
                SELIC: _bond_quote(base_day=date(2026, 12, 3), price="1")
            }
            result = tasks.refresh_tesouro_prices()
        bond.refresh_from_db()
        assert bond.current_price == Decimal("18925.53")
        assert result["skipped"] == 1

    def test_provider_failure_is_reported_not_raised(self, user):
        self._bond(user)
        adapter = MagicMock()
        adapter.get_bond_quotes.side_effect = DataSourceError("both down")
        with patch.object(tasks, "TesouroAdapter", return_value=adapter):
            result = tasks.refresh_tesouro_prices()
        assert result["failed"] == 1

    def test_rate_limit_is_reported(self, user):
        self._bond(user)
        adapter = MagicMock()
        adapter.get_bond_quotes.side_effect = RateLimitError("429")
        with patch.object(tasks, "TesouroAdapter", return_value=adapter):
            result = tasks.refresh_tesouro_prices()
        assert result["stopped_early"] is True

    def test_bonds_without_code_are_ignored(self, user):
        _held(user, symbol="X", asset_type=Asset.ASSET_TESOURO)
        adapter = MagicMock()
        with patch.object(tasks, "TesouroAdapter", return_value=adapter):
            result = tasks.refresh_tesouro_prices()
        adapter.get_bond_quotes.assert_not_called()
        assert result["updated"] == 0


class TestSchedule:
    def test_beat_schedule_registered(self):
        from config.celery_app import app

        schedule = app.conf.beat_schedule
        b3 = schedule["refresh-b3-quotes"]
        tesouro = schedule["refresh-tesouro-prices"]
        assert (
            b3["task"]
            == "personal_finance.data_sources.tasks.refresh_b3_quotes"
        )
        assert (
            tesouro["task"]
            == "personal_finance.data_sources.tasks.refresh_tesouro_prices"
        )
        # Trading hours, weekdays only.
        assert b3["schedule"].day_of_week == {1, 2, 3, 4, 5}
        assert min(b3["schedule"].hour) >= 10
        assert tesouro["schedule"].day_of_week == {1, 2, 3, 4, 5}


@pytest.mark.django_db
def test_recent_fetch_skips_even_if_quote_time_is_old(user):
    """Delayed quotes carry an old timestamp; skip by fetch time, not quote time."""
    _held(user, symbol="PETR4", asset_type=Asset.ASSET_STOCK, exchange="B3")
    manager = MagicMock()
    old_quote = _price("PETR4", "37.85")
    old_quote.last_updated = dj_timezone.now() - timedelta(hours=2)
    manager.get_current_price.return_value = old_quote
    with patch.object(tasks, "data_source_manager", manager):
        tasks.refresh_b3_quotes()
        second = tasks.refresh_b3_quotes()
    assert manager.get_current_price.call_count == 1
    assert second["skipped"] == 1
