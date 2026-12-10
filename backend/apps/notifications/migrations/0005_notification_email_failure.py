from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("notifications", "0004_pushsubscription")]

    operations = [
        migrations.AddField(
            model_name="notification",
            name="email_failed_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="notification",
            name="email_failure_code",
            field=models.CharField(blank=True, default="", max_length=80),
        ),
    ]
