import catalog.fields
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('catalog', '0009_flat_extraction_prompt'),
    ]

    operations = [
        # A rename keeps the saved (OpenAI) key.
        migrations.RenameField(model_name='pipelinesettings', old_name='openai_api_key', new_name='llm_secret'),
        migrations.AlterField(
            model_name='pipelinesettings',
            name='llm_secret',
            field=catalog.fields.EncryptedField(blank=True, help_text="The provider's API key. Leave empty to keep the saved key.", verbose_name='LLM API key'),
        ),
        migrations.AddField(
            model_name='pipelinesettings',
            name='llm_provider',
            field=models.CharField(choices=[('openai', 'OpenAI'), ('anthropic', 'Anthropic')], default='openai', max_length=20, verbose_name='LLM provider'),
        ),
        migrations.AlterField(
            model_name='pipelinesettings',
            name='model',
            field=models.CharField(default='gpt-6-luna', help_text="The provider's model ID, eg: gpt-6-luna (OpenAI), claude-haiku-5-5 (Anthropic).", max_length=100),
        ),
    ]
