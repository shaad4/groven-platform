from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("request_management", "0006_request_overdue_notified_at")]

    operations = [
        migrations.AddField(
            model_name="file",
            name="storage_provider",
            field=models.CharField(blank=True, default="", max_length=20),
        ),
        migrations.AddField(
            model_name="file",
            name="storage_bucket",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
    ]
