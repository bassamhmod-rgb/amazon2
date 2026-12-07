from django.core.validators import FileExtensionValidator
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("dashboard", "0014_expense_representative_warehouse")]

    operations = [
        migrations.CreateModel(
            name="WindowsInstaller",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("title", models.CharField("الاسم", max_length=160)),
                ("version", models.CharField("الإصدار", max_length=40, blank=True)),
                ("file", models.FileField("ملف التثبيت", upload_to="windows_installers/", validators=[FileExtensionValidator(["exe", "msi"])])),
                ("notes", models.TextField("ملاحظات", blank=True)),
                ("created_at", models.DateTimeField("تاريخ الإضافة", auto_now_add=True)),
                ("updated_at", models.DateTimeField("آخر تعديل", auto_now=True)),
            ],
            options={
                "ordering": ["-created_at", "-id"],
                "verbose_name": "ملف تثبيت ويندوز",
                "verbose_name_plural": "ملفات تثبيت ويندوز",
            },
        ),
    ]
