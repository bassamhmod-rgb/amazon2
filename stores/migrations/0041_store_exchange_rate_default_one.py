from decimal import Decimal

from django.db import migrations, models


def replace_unset_rates(apps, schema_editor):
    # Zero was the old unset default, not a usable exchange rate.
    # Keep this placeholder older than a real rate supplied by a device.
    apps.get_model("stores", "Store").objects.using(
        schema_editor.connection.alias
    ).filter(exchange_rate=0).update(
        exchange_rate=Decimal("1.00"), exchange_rate_updated_at=0
    )


class Migration(migrations.Migration):
    dependencies = [("stores", "0040_store_merchant_details")]

    operations = [
        migrations.AlterField(
            model_name="store",
            name="exchange_rate",
            field=models.DecimalField(
                max_digits=12, decimal_places=2, default=Decimal("1.00"),
                help_text="سعر صرف الدولار مقابل الليرة السورية (1 USD = ? SYP)",
            ),
        ),
        migrations.RunPython(replace_unset_rates, migrations.RunPython.noop),
    ]
