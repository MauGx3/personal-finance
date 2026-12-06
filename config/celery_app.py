import os

from celery import Celery
from celery.schedules import crontab
from celery.signals import setup_logging

# set the default Django settings module for the 'celery' program.
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.local")

app = Celery("personal_finance")

# Using a string here means the worker doesn't have to serialize
# the configuration object to child processes.
# - namespace='CELERY' means all celery-related configuration keys
#   should have a `CELERY_` prefix.
app.config_from_object("django.conf:settings", namespace="CELERY")


@setup_logging.connect
def config_loggers(*args, **kwargs):
    from logging.config import dictConfig  # noqa: PLC0415

    from django.conf import settings  # noqa: PLC0415

    # SECURITY AUDIT: dictConfig() configures logging system
    # Ensure LOGGING settings don't expose sensitive information:
    # - Check log levels are appropriate for production
    # - Verify no sensitive data is logged in debug mode
    # - Confirm log storage location is secure
    dictConfig(settings.LOGGING)


# Load task modules from all registered Django app configs.
app.autodiscover_tasks()

# Periodic tasks. The DatabaseScheduler (CELERY_BEAT_SCHEDULER) copies these
# into django-celery-beat's tables on start, where they can be edited in the
# admin. Times are in CELERY_TIMEZONE (America/Sao_Paulo).
app.conf.beat_schedule = {
    # B3 regular session runs roughly 10:00-18:00 BRT. Quotes are delayed on
    # brapi's free plan, so every 15 minutes is enough; the task skips assets
    # refreshed within BRAPI_QUOTE_CACHE_SECONDS.
    "refresh-b3-quotes": {
        "task": "personal_finance.data_sources.tasks.refresh_b3_quotes",
        "schedule": crontab(
            minute="*/15", hour="10-18", day_of_week="mon-fri"
        ),
    },
    # Tesouro Direto publishes prices once per business day in the morning.
    # Two runs cover a late update; the task never moves a price backwards.
    "refresh-tesouro-prices": {
        "task": "personal_finance.data_sources.tasks.refresh_tesouro_prices",
        "schedule": crontab(minute=41, hour="11,17", day_of_week="mon-fri"),
    },
}
