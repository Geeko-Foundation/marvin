"""List a provider's main balances and set one as the main account."""

from django.core.management.base import BaseCommand, CommandError

from funds import lifecycle


class Command(BaseCommand):
    help = 'funds_main <provider> lists main balances still to set up; add --use <balance id> to set one.'

    def add_arguments(self, parser):
        parser.add_argument('provider')
        parser.add_argument('--use', help="The provider's balance id to record as the main account.")

    def handle(self, *args, provider, use, **options):
        try:
            if use:
                account = lifecycle.set_main_account(provider, use)
                self.stdout.write(f'{account.label} is now the main {account.currency} account ({account.external_id}).')
                return
            candidates = lifecycle.main_candidates(provider)
        except lifecycle.LifecycleError as exc:
            raise CommandError(str(exc))
        if not candidates:
            self.stdout.write('Nothing to set up.')
        for c in candidates:
            self.stdout.write(f'{c.external_id}\t{c.currency}\tholds {c.balance}')
