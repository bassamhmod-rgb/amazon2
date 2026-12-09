from django.db import migrations


def seed_settings(apps, schema_editor):
    apps.get_model("core", "PlatformSettings").objects.using(
        schema_editor.connection.alias
    ).get_or_create(pk=1)


class Migration(migrations.Migration):
    dependencies = [("core", "0001_initial")]
    operations = [migrations.RunPython(seed_settings, migrations.RunPython.noop)]
