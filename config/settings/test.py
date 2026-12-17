"""Test settings: in-memory database, fast hashing, no network."""

from .base import *  # skipcq: PYL-W0614 - settings modules extend base on purpose

DEBUG = False
SECRET_KEY = "test-secret-key"
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
STORAGES["staticfiles"] = {
    "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
}
PRICE_PROVIDERS = {
    **PRICE_PROVIDERS,
    "fake": "tests.fakes.FakeProvider",
}
PRICE_PROVIDER = "fake"
PRICE_PROVIDER_BY_EXCHANGE = {}  # tests never reach the Treasury's site
TESOURO_PRICES_URL = "https://tesouro.invalid/prices.csv"
MIDDLEWARE = [m for m in MIDDLEWARE if "whitenoise" not in m]
