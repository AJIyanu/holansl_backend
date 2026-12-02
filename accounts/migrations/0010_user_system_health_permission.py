from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("accounts", "0009_authenticationsession_city_and_more")]

    operations = [
        migrations.AlterModelOptions(
            name="user",
            options={
                "permissions": [("view_system_health", "Can view system health")],
                "verbose_name": "user",
                "verbose_name_plural": "users",
            },
        ),
    ]
