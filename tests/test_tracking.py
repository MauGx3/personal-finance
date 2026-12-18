"""Stock tracking: watchlist, quotes and performance, price alerts."""

from datetime import date, timedelta
from decimal import Decimal
from io import StringIO

import pytest
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError
from django.urls import reverse
from rest_framework.test import APIClient

from apps.assets.models import Asset, Exchange
from apps.data_sources.models import PriceQuote
from apps.tracking import services
from apps.tracking.models import Condition, PriceAlert, WatchedAsset
from tests.fakes import FakeProvider

pytestmark = pytest.mark.django_db


def quote(asset, day, close):
    return PriceQuote.objects.create(asset=asset, day=date.fromisoformat(day), close=Decimal(close))


@pytest.fixture
def api(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


@pytest.fixture
def web(client, user):
    client.force_login(user)
    return client


# --- quotes and performance -------------------------------------------------


def test_latest_quote_has_day_change(petr4):
    quote(petr4, "2024-06-03", "40")
    quote(petr4, "2024-06-04", "42")
    result = services.latest_quote(petr4)
    assert result.price == Decimal("42") and result.day == date(2024, 6, 4)
    assert result.previous_close == Decimal("40")
    assert result.change == Decimal("2")
    assert result.change_pct == Decimal("5.00")


def test_latest_quote_edge_cases(petr4):
    assert services.latest_quote(petr4) is None
    quote(petr4, "2024-06-03", "40")
    single = services.latest_quote(petr4)
    assert single.price == Decimal("40")
    assert single.previous_close is None and single.change is None and single.change_pct is None


def test_performance_uses_close_on_or_before_each_period_start(petr4):
    quote(petr4, "2023-06-09", "20")  # Friday before the one-year start: used for 1Y
    quote(petr4, "2023-12-29", "25")  # last close of the previous year: used for YTD
    quote(petr4, "2024-05-31", "30")  # Friday before the one-week start (a Monday)
    quote(petr4, "2024-06-10", "33")
    perf = services.performance(petr4)
    assert perf["1W"] == Decimal("10.00")
    assert perf["YTD"] == Decimal("32.00")
    assert perf["1Y"] == Decimal("65.00")


def test_performance_is_none_without_enough_history(petr4):
    assert all(value is None for value in services.performance(petr4).values())
    quote(petr4, "2024-06-10", "33")
    perf = services.performance(petr4)
    assert perf["1M"] is None and perf["1Y"] is None


def test_performance_ignores_a_stale_base_close(petr4):
    quote(petr4, "2024-01-02", "20")  # months before the one-week start: too old to use
    quote(petr4, "2024-06-10", "33")
    perf = services.performance(petr4)
    assert perf["1W"] is None and perf["1M"] is None and perf["3M"] is None
    assert perf["6M"] is None  # history starts after 2023-12-11: the period is not covered


def test_year_range(petr4):
    assert services.year_range(petr4) is None
    quote(petr4, "2023-01-02", "5")  # older than a year before the latest close: ignored
    quote(petr4, "2023-09-01", "18")
    quote(petr4, "2024-03-01", "45")
    quote(petr4, "2024-06-10", "33")
    assert services.year_range(petr4) == (Decimal("18"), Decimal("45"))


def test_pct_change_guards_zero_and_missing():
    assert services.pct_change(Decimal("0"), Decimal("5")) is None
    assert services.pct_change(None, Decimal("5")) is None
    assert services.pct_change(Decimal("8"), Decimal("6")) == Decimal("-25.00")


# --- watchlist model ---------------------------------------------------------


def test_watched_asset_is_unique_per_user(user, other_user, petr4):
    WatchedAsset.objects.create(user=user, asset=petr4)
    WatchedAsset.objects.create(user=other_user, asset=petr4)
    with pytest.raises(IntegrityError):
        WatchedAsset.objects.create(user=user, asset=petr4)


def test_watched_asset_zone(user, petr4):
    entry = WatchedAsset(
        user=user, asset=petr4, target_buy=Decimal("30"), target_sell=Decimal("50")
    )
    assert entry.zone(Decimal("29")) == "buy"
    assert entry.zone(Decimal("30")) == "buy"
    assert entry.zone(Decimal("40")) == ""
    assert entry.zone(Decimal("50")) == "sell"
    assert entry.zone(None) == ""
    assert WatchedAsset(user=user, asset=petr4).zone(Decimal("1")) == ""


def test_watched_asset_rejects_crossed_targets(user, petr4):
    entry = WatchedAsset(
        user=user, asset=petr4, target_buy=Decimal("50"), target_sell=Decimal("40")
    )
    with pytest.raises(ValidationError):
        entry.full_clean()


# --- alerts ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("condition", "threshold", "reference", "met", "not_met"),
    [
        (Condition.ABOVE, "40", None, "40", "39.99"),
        (Condition.BELOW, "40", None, "40", "40.01"),
        (Condition.RISE_PCT, "10", "30", "33", "32.99"),
        (Condition.FALL_PCT, "10", "30", "27", "27.01"),
    ],
)
def test_alert_conditions(user, petr4, condition, threshold, reference, met, not_met):
    alert = PriceAlert(
        user=user,
        asset=petr4,
        condition=condition,
        threshold=Decimal(threshold),
        reference_price=Decimal(reference) if reference else None,
    )
    assert alert.is_met(Decimal(met))
    assert not alert.is_met(Decimal(not_met))


def test_percentage_alert_needs_a_reference_price(user, petr4):
    alert = PriceAlert(user=user, asset=petr4, condition=Condition.RISE_PCT, threshold=10)
    with pytest.raises(ValidationError):
        alert.full_clean()
    with pytest.raises(IntegrityError):
        alert.save()


def test_alert_threshold_must_be_positive(user, petr4):
    with pytest.raises(IntegrityError):
        PriceAlert.objects.create(user=user, asset=petr4, condition=Condition.ABOVE, threshold=0)


def test_check_alerts_triggers_once_and_records_the_price(user, other_user, petr4, aapl):
    quote(petr4, "2024-06-03", "41")
    hit = PriceAlert.objects.create(user=user, asset=petr4, condition=Condition.ABOVE, threshold=40)
    miss = PriceAlert.objects.create(
        user=user, asset=petr4, condition=Condition.BELOW, threshold=30
    )
    unpriced = PriceAlert.objects.create(
        user=user, asset=aapl, condition=Condition.ABOVE, threshold=1
    )
    theirs = PriceAlert.objects.create(
        user=other_user, asset=petr4, condition=Condition.ABOVE, threshold=40
    )

    assert services.check_alerts(user) == [hit]
    hit.refresh_from_db()
    assert not hit.is_active
    assert hit.triggered_on == date(2024, 6, 3) and hit.triggered_price == Decimal("41")
    for alert in (miss, unpriced, theirs):
        alert.refresh_from_db()
        assert alert.is_active and alert.triggered_on is None

    assert services.check_alerts(user) == []  # an alert fires once until re-armed


def test_check_alerts_without_user_covers_everyone(user, other_user, petr4):
    quote(petr4, "2024-06-03", "41")
    for owner in (user, other_user):
        PriceAlert.objects.create(user=owner, asset=petr4, condition=Condition.ABOVE, threshold=40)
    assert len(services.check_alerts()) == 2


def test_rearm_resets_trigger_and_reference(user, petr4):
    quote(petr4, "2024-06-03", "33")
    alert = PriceAlert.objects.create(
        user=user, asset=petr4, condition=Condition.RISE_PCT, threshold=10, reference_price=30
    )
    services.check_alerts(user)
    alert.refresh_from_db()
    assert not alert.is_active

    services.rearm(alert)
    alert.refresh_from_db()
    assert alert.is_active and alert.triggered_on is None and alert.triggered_price is None
    assert alert.reference_price == Decimal("33")
    assert services.check_alerts(user) == []


# --- syncing watched assets --------------------------------------------------


def test_sync_watched_assets_fetches_unheld_watched_assets_only(
    user, portfolio, petr4, aapl, trade
):
    trade(petr4, "BUY", "2024-01-10", 10, 20)  # held: sync_prices covers it
    WatchedAsset.objects.create(user=user, asset=petr4)
    WatchedAsset.objects.create(user=user, asset=aapl)
    inactive = Asset.objects.create(ticker="OIBR3", exchange=Exchange.B3, is_active=False)
    WatchedAsset.objects.create(user=user, asset=inactive)

    report = services.sync_watched_assets(FakeProvider(), start=date.today() - timedelta(days=7))
    assert list(report.quotes) == ["AAPL"]
    assert report.quotes["AAPL"] > 0
    assert not petr4.quotes.exists() and not inactive.quotes.exists()


def test_sync_watched_assets_includes_alert_assets_and_collects_errors(user):
    unknown = Asset.objects.create(ticker="ZZZZ3", exchange=Exchange.B3)
    PriceAlert.objects.create(user=user, asset=unknown, condition=Condition.ABOVE, threshold=1)
    report = services.sync_watched_assets(FakeProvider())
    assert "ZZZZ3" in report.errors and report.quotes == {}


def test_track_stocks_command(user, aapl):
    WatchedAsset.objects.create(user=user, asset=aapl)
    PriceAlert.objects.create(user=user, asset=aapl, condition=Condition.ABOVE, threshold=150)
    out = StringIO()
    call_command("track_stocks", "--days", "7", stdout=out)
    output = out.getvalue()
    assert "AAPL:" in output
    assert "ALERT AAPL" in output and "1 alert triggered" in output


def test_track_stocks_command_skip_sync(user, aapl):
    PriceAlert.objects.create(user=user, asset=aapl, condition=Condition.ABOVE, threshold=150)
    out = StringIO()
    call_command("track_stocks", "--skip-sync", stdout=out)
    assert not aapl.quotes.exists()
    assert "0 alerts triggered" in out.getvalue()


# --- REST API ------------------------------------------------------------------


def test_tracking_api_requires_authentication():
    assert APIClient().get("/api/watchlist/").status_code in (401, 403)
    assert APIClient().get("/api/alerts/").status_code in (401, 403)


def test_watchlist_api_is_scoped_and_unique(api, user, other_user, petr4, aapl):
    WatchedAsset.objects.create(user=other_user, asset=aapl)
    quote(petr4, "2024-06-03", "40")
    quote(petr4, "2024-06-04", "42")

    created = api.post("/api/watchlist/", {"asset": petr4.pk, "target_buy": "35"}, format="json")
    assert created.status_code == 201, created.json()
    assert WatchedAsset.objects.get(asset=petr4).user == user

    listing = api.get("/api/watchlist/").json()["results"]
    assert [row["ticker"] for row in listing] == ["PETR4"]
    assert listing[0]["price"] == "42.00000000" and listing[0]["change_pct"] == "5.00"

    duplicate = api.post("/api/watchlist/", {"asset": petr4.pk}, format="json")
    assert duplicate.status_code == 400

    crossed = api.post(
        "/api/watchlist/",
        {"asset": aapl.pk, "target_buy": "50", "target_sell": "40"},
        format="json",
    )
    assert crossed.status_code == 400

    theirs = WatchedAsset.objects.get(user=other_user)
    assert api.get(f"/api/watchlist/{theirs.pk}/").status_code == 404
    assert api.delete(f"/api/watchlist/{theirs.pk}/").status_code == 404


def test_alerts_api_create_check_and_rearm(api, user, other_user, petr4):
    quote(petr4, "2024-06-03", "30")

    pct = api.post(
        "/api/alerts/",
        {"asset": petr4.pk, "condition": "RISE_PCT", "threshold": "10"},
        format="json",
    )
    assert pct.status_code == 201, pct.json()
    assert pct.json()["reference_price"] == "30.00000000"  # defaults to the latest close
    assert pct.json()["target_price"] == "33.00"

    above = api.post(
        "/api/alerts/",
        {"asset": petr4.pk, "condition": "ABOVE", "threshold": "31"},
        format="json",
    )
    assert above.status_code == 201

    zero = api.post(
        "/api/alerts/",
        {"asset": petr4.pk, "condition": "ABOVE", "threshold": "0"},
        format="json",
    )
    assert zero.status_code == 400

    quote(petr4, "2024-06-04", "32")
    checked = api.post("/api/alerts/check/").json()
    assert [row["id"] for row in checked["triggered"]] == [above.json()["id"]]

    rearmed = api.post(f"/api/alerts/{above.json()['id']}/rearm/")
    assert rearmed.status_code == 200 and rearmed.json()["is_active"] is True

    theirs = PriceAlert.objects.create(
        user=other_user, asset=petr4, condition=Condition.ABOVE, threshold=1
    )
    assert api.get(f"/api/alerts/{theirs.pk}/").status_code == 404
    assert [row["id"] for row in api.get("/api/alerts/").json()["results"]] == [
        above.json()["id"],
        pct.json()["id"],
    ]


def test_percentage_alert_api_without_prices_is_rejected(api, petr4):
    response = api.post(
        "/api/alerts/",
        {"asset": petr4.pk, "condition": "FALL_PCT", "threshold": "5"},
        format="json",
    )
    assert response.status_code == 400
    assert "reference_price" in response.json()


def test_asset_quote_endpoint(api, petr4, aapl):
    quote(petr4, "2024-06-03", "40")
    quote(petr4, "2024-06-04", "42")
    data = api.get(f"/api/assets/{petr4.pk}/quote/").json()
    assert data["ticker"] == "PETR4" and data["price"] == "42.00"
    assert data["change_pct"] == "5.00" and data["day"] == "2024-06-04"
    assert data["year_low"] == "40.00" and data["year_high"] == "42.00"
    assert set(data["performance"]) == {"1W", "1M", "3M", "6M", "YTD", "1Y"}

    empty = api.get(f"/api/assets/{aapl.pk}/quote/").json()
    assert empty["price"] is None and empty["year_low"] is None


# --- web pages -------------------------------------------------------------------


def test_watchlist_page_requires_login(client):
    response = client.get(reverse("tracking:watchlist"))
    assert response.status_code == 302 and response.url.startswith("/login/")


def test_watchlist_page_lists_entries_and_alerts(web, user, other_user, petr4):
    quote(petr4, "2024-06-03", "40")
    quote(petr4, "2024-06-04", "42")
    WatchedAsset.objects.create(user=user, asset=petr4, target_sell=Decimal("41"))
    theirs = Asset.objects.create(ticker="VALE3", exchange=Exchange.B3)
    WatchedAsset.objects.create(user=other_user, asset=theirs)
    PriceAlert.objects.create(user=user, asset=petr4, condition=Condition.BELOW, threshold=30)

    content = web.get(reverse("tracking:watchlist")).content.decode()
    assert "PETR4" in content and "VALE3" not in content
    assert "+5,0%" in content
    assert "Sell zone" in content
    assert "at or below" in content


def test_add_update_and_remove_from_watchlist(web, user):
    url = reverse("tracking:watch-add")
    response = web.post(url, {"ticker": "petr4", "exchange": "B3", "target_buy": "30"})
    assert response.status_code == 302
    entry = WatchedAsset.objects.get(user=user)
    assert entry.asset.ticker == "PETR4" and entry.target_buy == Decimal("30")

    web.post(url, {"ticker": "PETR4", "exchange": "B3", "target_buy": "28"})
    entry.refresh_from_db()
    assert WatchedAsset.objects.count() == 1 and entry.target_buy == Decimal("28")

    bad = web.post(url, {"ticker": "not a ticker!", "exchange": "B3"})
    assert bad.status_code == 200 and WatchedAsset.objects.count() == 1
    assert Asset.objects.count() == 1  # no stray asset from the invalid form

    web.post(reverse("tracking:watch-remove", args=[entry.pk]))
    assert not WatchedAsset.objects.exists()


def test_cannot_touch_another_users_entries(web, other_user, petr4):
    entry = WatchedAsset.objects.create(user=other_user, asset=petr4)
    alert = PriceAlert.objects.create(
        user=other_user, asset=petr4, condition=Condition.ABOVE, threshold=1
    )
    assert web.post(reverse("tracking:watch-remove", args=[entry.pk])).status_code == 404
    assert web.post(reverse("tracking:alert-delete", args=[alert.pk])).status_code == 404
    assert web.post(reverse("tracking:alert-rearm", args=[alert.pk])).status_code == 404
    assert WatchedAsset.objects.exists() and PriceAlert.objects.exists()


def test_add_rearm_and_delete_alert_on_the_page(web, user, petr4):
    quote(petr4, "2024-06-03", "30")
    url = reverse("tracking:alert-add")
    response = web.post(
        url, {"ticker": "PETR4", "exchange": "B3", "condition": "FALL_PCT", "threshold": "10"}
    )
    assert response.status_code == 302
    alert = PriceAlert.objects.get(user=user)
    assert alert.reference_price == Decimal("30")

    no_prices = web.post(
        url, {"ticker": "AAPL", "exchange": "NASDAQ", "condition": "RISE_PCT", "threshold": "5"}
    )
    assert no_prices.status_code == 200 and PriceAlert.objects.count() == 1
    assert b"No stored price" in no_prices.content

    alert.is_active = False
    alert.save()
    web.post(reverse("tracking:alert-rearm", args=[alert.pk]))
    alert.refresh_from_db()
    assert alert.is_active

    web.post(reverse("tracking:alert-delete", args=[alert.pk]))
    assert not PriceAlert.objects.exists()


def test_sync_button_updates_prices_and_checks_alerts(web, user, aapl):
    WatchedAsset.objects.create(user=user, asset=aapl)
    PriceAlert.objects.create(user=user, asset=aapl, condition=Condition.ABOVE, threshold=150)
    response = web.post(reverse("tracking:sync"))
    assert response.status_code == 302 and response.url == reverse("tracking:watchlist")
    assert aapl.quotes.exists()
    assert not PriceAlert.objects.get().is_active
    assert web.get(reverse("tracking:sync")).status_code == 405


def test_dashboard_flags_triggered_alerts(web, user, petr4):
    PriceAlert.objects.create(
        user=user,
        asset=petr4,
        condition=Condition.ABOVE,
        threshold=40,
        is_active=False,
        triggered_on=date(2024, 6, 3),
        triggered_price=Decimal("41"),
    )
    assert "1 price alert triggered" in web.get("/").content.decode()


def test_asset_page_shows_performance_and_watch_state(web, user, petr4):
    quote(petr4, "2024-06-03", "40")
    WatchedAsset.objects.create(user=user, asset=petr4)
    content = web.get(reverse("assets:detail", args=[petr4.pk])).content.decode()
    assert "Performance" in content and "On your watchlist" in content
