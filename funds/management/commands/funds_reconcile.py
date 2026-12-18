"""Compare the ledger with what each provider reports. Safe to repeat."""

from django.core.management.base import BaseCommand

from funds import reconcile
from funds.reconcile import line_state


class Command(BaseCommand):
    help = 'Weekly check of the ledger against the provider. --if-due skips it if one ran recently.'

    def add_arguments(self, parser):
        parser.add_argument('--if-due', action='store_true', help='Only run if the last weekly check is old enough.')

    def handle(self, *args, if_due, **options):
        if if_due and not reconcile.due():
            self.stdout.write('Not due yet.')
            return
        run = reconcile.run_check()
        lines = list(run.lines.select_related('account'))
        for line in lines:
            if line.difference:
                self.stdout.write(self.style.WARNING(
                    f'{line.account.label}: ledger {line.ledger_balance}, provider {line.provider_balance} '
                    f'({line_state(line)})'))
        self.stdout.write(f'{len(lines)} account(s) checked, {sum(1 for l in lines if l.difference)} difference(s).')
        if run.notes:
            self.stdout.write(run.notes)
