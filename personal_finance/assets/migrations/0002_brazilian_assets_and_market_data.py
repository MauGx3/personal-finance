"""Brazilian assets (B3 stocks/FIIs, Tesouro Direto) and stored market data.

Hand-written to contain only these columns. The model already differed from
0001_initial before this change (portfolio constraint, index names, id
types); that drift is left for its own migration rather than mixed in here.
All new columns are nullable or have defaults, so existing rows need no
backfill.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("assets", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="asset",
            name="current_price",
            field=models.DecimalField(
                blank=True, decimal_places=8, max_digits=20, null=True
            ),
        ),
        migrations.AddField(
            model_name="asset",
            name="data_source",
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AddField(
            model_name="asset",
            name="day_high",
            field=models.DecimalField(
                blank=True, decimal_places=8, max_digits=20, null=True
            ),
        ),
        migrations.AddField(
            model_name="asset",
            name="day_low",
            field=models.DecimalField(
                blank=True, decimal_places=8, max_digits=20, null=True
            ),
        ),
        migrations.AddField(
            model_name="asset",
            name="external_id",
            field=models.CharField(blank=True, db_index=True, max_length=64),
        ),
        migrations.AddField(
            model_name="asset",
            name="figi",
            field=models.CharField(blank=True, max_length=32),
        ),
        migrations.AddField(
            model_name="asset",
            name="indexer",
            field=models.CharField(
                blank=True,
                choices=[
                    ("SELIC", "Selic"),
                    ("IPCA", "IPCA"),
                    ("PREFIXADO", "Prefixado"),
                    ("IGPM", "IGP-M"),
                ],
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="asset",
            name="industry",
            field=models.CharField(blank=True, max_length=128),
        ),
        migrations.AddField(
            model_name="asset",
            name="is_tradeable",
            field=models.BooleanField(default=True),
        ),
        migrations.AddField(
            model_name="asset",
            name="last_price_update",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="asset",
            name="market_cap",
            field=models.DecimalField(
                blank=True, decimal_places=2, max_digits=24, null=True
            ),
        ),
        migrations.AddField(
            model_name="asset",
            name="maturity_date",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="asset",
            name="previous_close",
            field=models.DecimalField(
                blank=True, decimal_places=8, max_digits=20, null=True
            ),
        ),
        migrations.AddField(
            model_name="asset",
            name="primary_exchange",
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AddField(
            model_name="asset",
            name="sector",
            field=models.CharField(blank=True, max_length=128),
        ),
        migrations.AddField(
            model_name="asset",
            name="volume",
            field=models.BigIntegerField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="asset",
            name="asset_type",
            field=models.CharField(
                choices=[
                    ("STOCK", "Stock"),
                    ("BOND", "Bond"),
                    ("CRYPTO", "Crypto"),
                    ("CASH", "Cash"),
                    ("FUND", "Fund"),
                    ("ETF", "ETF"),
                    ("FOREX", "Forex"),
                    ("FOREIGN_STOCK", "Foreign stock"),
                    ("FII", "FII (Brazilian real-estate fund)"),
                    ("TESOURO_DIRETO", "Tesouro Direto bond"),
                ],
                db_index=True,
                max_length=32,
            ),
        ),
    ]
