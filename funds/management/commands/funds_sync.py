from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from funds import ingest
from funds.base import ProviderError
from funds.models import FundAccount
from funds.registry import get_all_providers, get_provider


class Command(BaseCommand):
    help = (
        'Read incoming payments from a provider into the ledger. Safe to repeat. '
        'For the manual provider, give the statement file with --file.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--provider', required=True, help='Provider id, for example manual.')
        parser.add_argument('--file', help='A statement CSV (manual provider only).')

    def handle(self, *args, provider, file=None, **options):
        instance = get_provider(provider)
        if instance is None:
            known = ', '.join(p.provider_id for p in get_all_providers()) or 'none'
            raise CommandError(f'Unknown provider "{provider}". Loaded: {known}.')
        created = 0
        try:
            if file:
                if not hasattr(instance, 'load'):
                    raise CommandError(f'{provider} does not read statement files.')
                rows = instance.load(Path(file).read_text(encoding='utf-8-sig'))
                self.stdout.write(f'Read {rows} row(s) from {file}.')
                account_ids = instance.accounts_in_file()
            else:
                account_ids = list(
                    FundAccount.objects.filter(provider=provider, is_active=True)
                    .exclude(external_id='').values_list('external_id', flat=True)
                )
            for external_id in account_ids:
                account = FundAccount.objects.filter(provider=provider, external_id=external_id).first()
                if account is None:
                    # Not registered: record under an unregistered account so it stays visible.
                    new = ingest.record(instance.list_incoming(external_id, None))
                else:
                    new = ingest.sync_account(instance, account)
                created += len(new)
        except ProviderError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(f'{created} new payment(s) recorded.'))
