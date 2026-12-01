from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [('catalog', '0029_jobserver_image')]
    operations = [
        migrations.DeleteModel(name='JobServerSettings'),
        migrations.DeleteModel(name='WorkerRun'),
    ]
