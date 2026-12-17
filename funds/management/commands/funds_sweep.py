"""Sweep matched donations from pool and shared-intake accounts into their event accounts."""

from django.core.management.base import BaseCommand, CommandError

from funds import sweep


class Command(BaseCommand):
    help = 'Move matched inbound money into event accounts. Safe to repeat; --dry-run only reports.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='List what would be swept; move nothing.')

    def handle(self, *args, dry_run, **options):
        if not sweep.enabled():
            raise CommandError('Inbound money is switched off (FUNDS_INBOUND_ENABLED is false).')
        report = sweep.sweep_pending(dry_run=dry_run)
        for e in report.would_sweep:
            self.stdout.write(f'Would sweep {e.amount} {e.currency} from {e.account.label} to {e.earmarked_to.label}')
        for e in report.swept:
            self.stdout.write(f'Swept {e.amount} {e.currency} from {e.account.label} to {e.earmarked_to.label}')
        for e, why in report.skipped:
            self.stdout.write(f'Skipped {e.amount} {e.currency} for {e.earmarked_to.label}: {why}')
        for e, why in report.failed:
            self.stderr.write(f'FAILED {e.amount} {e.currency} for {e.earmarked_to.label}: {why}')
        if not (report.swept or report.would_sweep or report.failed or report.skipped):
            self.stdout.write('Nothing to sweep.')
        if report.failed:
            raise CommandError(f'{len(report.failed)} sweep(s) failed; the money is still in the pool account.')
