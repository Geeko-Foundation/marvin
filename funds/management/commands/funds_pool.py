"""Give events inbound account details from the pool, and serve the waiting list."""

from datetime import datetime, time, timezone as dt_timezone

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError

from funds import pool
from funds.models import InboundAssignment


def _day_end(text):
    try:
        day = datetime.fromisoformat(text).date()
    except ValueError:
        raise CommandError(f'"{text}" is not a date (use YYYY-MM-DD).')
    return datetime.combine(day, time(23, 59, 59), tzinfo=dt_timezone.utc)


class Command(BaseCommand):
    help = 'funds_pool assign <app.model> <pk> --currency EUR --until 2027-07-31 | funds_pool process'

    def add_arguments(self, parser):
        parser.add_argument('action', choices=['assign', 'process'])
        parser.add_argument('model', nargs='?', help='The host model, for example tsp.event.')
        parser.add_argument('pk', nargs='?', type=int)
        parser.add_argument('--currency')
        parser.add_argument('--until', help='Last day donations are expected (the 45-day window is added after).')
        parser.add_argument('--from', dest='start', help='First day (default: now).')
        parser.add_argument('--provider', default='')

    def handle(self, *args, action, model, pk, currency, until, start, provider, **options):
        try:
            if action == 'process':
                for a in pool.process_waiting():
                    self.stdout.write(f'Assigned {a.account.label} to {a.owner_label}.')
                self.stdout.write('Done.')
                return
            if not (model and pk and currency and until):
                raise CommandError('assign needs a model, a pk, --currency and --until.')
            try:
                owner = apps.get_model(model).objects.get(pk=pk)
            except (LookupError, ValueError):
                raise CommandError(f'"{model}" is not a model (use app_label.model).')
            except apps.get_model(model).DoesNotExist:
                raise CommandError(f'No {model} with pk {pk}.')
            result = pool.assign(owner, currency, valid_until=_day_end(until),
                                 valid_from=_day_end(start) if start else None, provider_id=provider)
        except pool.PoolError as exc:
            raise CommandError(str(exc))
        if isinstance(result, InboundAssignment):
            self.stdout.write(f'{result.owner_label}: {result.account.label}\n{result.account.receiving_details}')
        else:
            self.stdout.write(f'No account is free; {result.owner_label} is waiting for one and finance has been alerted.')
