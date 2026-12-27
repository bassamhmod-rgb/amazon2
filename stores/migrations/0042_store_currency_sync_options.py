from django.db import migrations, models
from django.core.validators import MaxValueValidator, MinValueValidator


class Migration(migrations.Migration):
    dependencies = [("stores", "0041_store_exchange_rate_default_one")]
    operations = [
        migrations.AddField(model_name="store", name="currency_alt_decimal_places",
                            field=models.PositiveSmallIntegerField(null=True, blank=True, validators=[MinValueValidator(0), MaxValueValidator(6)])),
        migrations.AddField(model_name="store", name="currency_dual_enabled", field=models.BooleanField(null=True, blank=True)),
        migrations.AddField(model_name="store", name="ask_invoice_input_currency", field=models.BooleanField(null=True, blank=True)),
        migrations.AddField(model_name="store", name="currency_adjust_product_prices_default", field=models.BooleanField(null=True, blank=True)),
    ]
