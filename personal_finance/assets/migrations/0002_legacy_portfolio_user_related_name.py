from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    """Rename the legacy Portfolio.user reverse accessor.

    Both ``assets.Portfolio`` and ``portfolios.Portfolio`` used
    ``related_name="portfolios"`` on the user model, which fails Django's
    system check (fields.E304/E305). Only this field changes here.
    """

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("assets", "0001_initial"),
    ]

    operations = [
        migrations.AlterField(
            model_name="portfolio",
            name="user",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="legacy_portfolios",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
    ]
