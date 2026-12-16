"""Dividend and provento tracking app configuration."""

from django.apps import AppConfig


class DividendsConfig(AppConfig):
    """Configuration for the dividends app."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "personal_finance.dividends"
    verbose_name = "Dividends"
