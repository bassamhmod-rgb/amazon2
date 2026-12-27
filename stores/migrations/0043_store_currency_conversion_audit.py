import django.core.serializers.json
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("stores", "0042_store_currency_sync_options")]
    operations = [
        migrations.CreateModel(
            name="StoreCurrencyConversionAudit",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("from_currency", models.CharField(max_length=3)),
                ("to_currency", models.CharField(max_length=3)),
                ("confirmed_rate", models.DecimalField(decimal_places=2, max_digits=12)),
                ("use_saved_rates", models.BooleanField()),
                ("payment_policy", models.CharField(max_length=12)),
                ("previous_values", models.JSONField(encoder=django.core.serializers.json.DjangoJSONEncoder)),
                ("store", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="currency_conversion_audits", to="stores.store")),
            ],
        ),
    ]
