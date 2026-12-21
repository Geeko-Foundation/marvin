from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('chat', '0003_hotel_thumbnails'),
    ]

    operations = [
        # The lower figure of the old range becomes the single price.
        migrations.RenameField('lodginginquiry', 'asked_rate_min', 'asked_rate'),
        migrations.RemoveField('lodginginquiry', 'asked_rate_max'),
        migrations.AddField(
            model_name='lodginginquiry',
            name='meets_policy',
            field=models.BooleanField(default=False),
        ),
    ]
