import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("catalog", "0025_gemini_concurrency")]

    operations = [
        migrations.AddField(
            model_name='job',
            name='auto_attempt',
            field=models.PositiveSmallIntegerField(default=0, help_text='Bounded automatic recovery attempt.'),
        ),
        migrations.AddField(
            model_name='job',
            name='available_at',
            field=models.DateTimeField(default=django.utils.timezone.now, help_text='Earliest time a queued job may run.'),
        ),
        migrations.AddField(
            model_name='job',
            name='health',
            field=models.JSONField(blank=True, default=dict, help_text='Structured stage outcomes and source measurements.'),
        ),
    ]
