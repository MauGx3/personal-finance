from django.apps import apps


def test_app_installed():
    config = apps.get_app_config("dividends")
    assert config.name == "personal_finance.dividends"
