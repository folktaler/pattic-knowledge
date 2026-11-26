import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('catalog', '0017_protected_fields_label'),
    ]

    operations = [
        migrations.RenameField('organization', 'cover_image', 'logo'),
        migrations.AddField('organization', 'icon', models.ForeignKey(
            blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+',
            to='wagtailimages.image', help_text='Small square mark shown next to the name.')),
    ]
