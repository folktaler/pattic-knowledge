from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('catalog', '0022_website_settings')]

    operations = [
        migrations.CreateModel(
            name='ExchangeRates',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('rates', models.JSONField(blank=True, default=dict, help_text='INR per currency unit.')),
                ('rate_date', models.DateField(blank=True, null=True)),
                ('fetched_at', models.DateTimeField(blank=True, null=True)),
            ],
            options={'verbose_name': 'Exchange rates'},
        ),
        migrations.RemoveField(model_name='scheme', name='amount_max_base'),
    ]
