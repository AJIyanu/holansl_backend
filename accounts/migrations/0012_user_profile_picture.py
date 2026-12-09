from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("accounts", "0011_staffprofile_profile_picture")]

    operations = [
        migrations.AddField(
            model_name="user",
            name="profile_picture_mime_type",
            field=models.CharField(blank=True, max_length=100),
        ),
        migrations.AddField(
            model_name="user",
            name="profile_picture_storage_path",
            field=models.CharField(blank=True, max_length=1500),
        ),
        migrations.AddField(
            model_name="user",
            name="profile_picture_updated_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RemoveField(
            model_name="staffprofile",
            name="profile_picture_mime_type",
        ),
        migrations.RemoveField(
            model_name="staffprofile",
            name="profile_picture_storage_path",
        ),
        migrations.RemoveField(
            model_name="staffprofile",
            name="profile_picture_updated_at",
        ),
    ]
