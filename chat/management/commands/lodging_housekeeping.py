from django.core.management.base import BaseCommand

from chat.services import run_housekeeping


class Command(BaseCommand):
    help = ('Remind hotels that have not answered, give up on the ones that stay quiet, '
            'and warn each room as holds run out. Run it hourly.')

    def handle(self, *args, **options):
        done = run_housekeeping()
        self.stdout.write(', '.join(f'{count} {name}' for name, count in done.items()))
