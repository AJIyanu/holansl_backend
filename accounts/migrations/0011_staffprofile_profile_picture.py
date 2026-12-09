from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("accounts", "0010_user_system_health_permission")]

    operations = [
        migrations.AddField(
            model_name="staffprofile",
            name="profile_picture_mime_type",
            field=models.CharField(blank=True, max_length=100),
        ),
        migrations.AddField(
            model_name="staffprofile",
            name="profile_picture_storage_path",
            field=models.CharField(blank=True, max_length=1500),
        ),
        migrations.AddField(
            model_name="staffprofile",
            name="profile_picture_updated_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
