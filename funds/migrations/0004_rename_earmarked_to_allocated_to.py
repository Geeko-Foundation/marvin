import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('funds', '0003_ledgerentry_earmarked_to'),
    ]

    operations = [
        migrations.RenameField(
            model_name='ledgerentry',
            old_name='earmarked_to',
            new_name='allocated_to',
        ),
        migrations.AlterField(
            model_name='ledgerentry',
            name='allocated_to',
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                related_name='allocated_entries', to='funds.fundaccount',
            ),
        ),
    ]
