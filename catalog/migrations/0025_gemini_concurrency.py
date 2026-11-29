import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('catalog', '0024_llmrequest')]

    operations = [
        migrations.AddField(
            model_name='pipelinesettings',
            name='llm_concurrency',
            field=models.PositiveSmallIntegerField(default=6, help_text='Maximum concurrent extraction/categorization calls per running adapter (1–32). Start with 6 for Gemini; lower this if your account hits rate limits. Organizations run sequentially. Changes apply to the next job.', validators=[django.core.validators.MinValueValidator(1), django.core.validators.MaxValueValidator(32)], verbose_name='Concurrent LLM calls'),
        ),
        migrations.AlterField(
            model_name='pipelinesettings',
            name='llm_provider',
            field=models.CharField(choices=[('openai', 'OpenAI'), ('anthropic', 'Anthropic'), ('gemini', 'Gemini')], default='openai', max_length=20, verbose_name='LLM provider'),
        ),
        migrations.AlterField(
            model_name='pipelinesettings',
            name='model',
            field=models.CharField(default='gpt-6-luna', help_text="The provider's model ID, eg: gpt-6-luna (OpenAI), claude-haiku-5-5 (Anthropic), gemini-3.8-flash (Gemini).", max_length=100),
        ),
    ]
