"""Test settings for the dividends app.

Extends the minimal test settings with the apps the dividends app depends on.
Adding ``personal_finance.portfolios`` to ``config.settings.test`` breaks an
existing test, so the dividends tests use this module instead:

    pytest --ds=config.settings.test_dividends personal_finance/dividends
"""

from config.settings.test import *  # noqa: F401,F403

INSTALLED_APPS = [
    *INSTALLED_APPS,  # noqa: F405
    "personal_finance.portfolios",
    "personal_finance.dividends",
]
