from django.core.validators import MinValueValidator
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("stores", "0039_warehouse_sales_from_main")]

    operations = [
        migrations.AddField(
            model_name="store",
            name="address",
            field=models.CharField(blank=True, max_length=500, verbose_name="العنوان"),
        ),
        migrations.AddField(
            model_name="store",
            name="copy_count",
            field=models.PositiveIntegerField(
                blank=True, null=True, validators=[MinValueValidator(1)],
                verbose_name="عدد النسخ",
            ),
        ),
        migrations.AddField(
            model_name="store",
            name="date",
            field=models.DateField(blank=True, null=True, verbose_name="التاريخ"),
        ),
    ]
