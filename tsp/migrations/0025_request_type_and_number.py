from django.conf import settings
from django.db import migrations, models


def number_existing_requests(apps, schema_editor):
    """Give requests that already exist a number each, in the order they were made."""
    TravelRequest = apps.get_model('tsp', 'TravelRequest')
    RequestCounter = apps.get_model('tsp', 'RequestCounter')
    last = settings.REQUEST_NUMBER_START - 1
    for req in TravelRequest.objects.order_by('pk'):
        last += 1
        TravelRequest.objects.filter(pk=req.pk).update(request_type='TSR', number=last)
    RequestCounter.objects.update_or_create(request_type='TSR', defaults={'last_number': last})


class Migration(migrations.Migration):

    dependencies = [
        ('tsp', '0024_alter_travelrequest_event'),
    ]

    operations = [
        migrations.CreateModel(
            name='RequestCounter',
            fields=[
                ('request_type', models.CharField(max_length=8, primary_key=True, serialize=False)),
                ('last_number', models.PositiveIntegerField()),
            ],
        ),
        migrations.AddField(
            model_name='travelrequest',
            name='request_type',
            field=models.CharField(
                choices=[('TSR', 'Travel Support Request')], default='TSR', editable=False, max_length=8),
        ),
        migrations.AddField(
            model_name='travelrequest',
            name='number',
            field=models.PositiveIntegerField(editable=False, null=True),
        ),
        migrations.RunPython(number_existing_requests, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='travelrequest',
            name='number',
            field=models.PositiveIntegerField(editable=False),
        ),
        migrations.AddConstraint(
            model_name='travelrequest',
            constraint=models.UniqueConstraint(fields=('request_type', 'number'), name='unique_request_number'),
        ),
    ]
