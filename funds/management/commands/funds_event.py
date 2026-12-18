"""Open, fund and close an event's account. Finance can do the same from the Funding screens."""

from decimal import Decimal, InvalidOperation

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError

from funds import lifecycle
from funds.models import FundAccount


class Command(BaseCommand):
    help = (
        'funds_event open|fund|close <app.model> <pk>. open creates the event account; fund moves money in '
        'from the main balance; close refuses while payments are open, then sweeps back what is left.'
    )

    def add_arguments(self, parser):
        parser.add_argument('action', choices=['open', 'fund', 'close'])
        parser.add_argument('model', help='The host model, for example tsp.event.')
        parser.add_argument('pk', type=int)
        parser.add_argument('--provider', help='Provider id (open only).')
        parser.add_argument('--currency', help='Three-letter currency (open only).')
        parser.add_argument('--name', default='', help='Account name (open only); default "EVT0042 <event>".')
        parser.add_argument('--amount', help='Amount to move in (fund only).')
        parser.add_argument('--moved-by-hand', action='store_true',
                            help='The provider cannot move money; it was moved at the bank, record it.')
        parser.add_argument('--movement-id', default='', help='Reuse the id of a failed attempt to retry safely.')

    def handle(self, *args, action, model, pk, **o):
        try:
            owner = apps.get_model(model).objects.get(pk=pk)
        except (LookupError, ValueError):
            raise CommandError(f'"{model}" is not a model (use app_label.model).')
        except apps.get_model(model).DoesNotExist:
            raise CommandError(f'No {model} with pk {pk}.')
        try:
            if action == 'open':
                if not o['provider'] or not o['currency']:
                    raise CommandError('open needs --provider and --currency.')
                account = lifecycle.open_account(owner, provider_id=o['provider'],
                                                 currency=o['currency'].upper(), name=o['name'])
                verb = 'Already existed, using' if getattr(account, 'reused', False) else 'Opened'
                self.stdout.write(f'{verb} {account.label} ({account.provider} {account.external_id}).')
                return
            account = lifecycle.open_account_for(owner)
            if account is None:
                raise CommandError(f'{owner} has no open account.')
            if action == 'fund':
                try:
                    amount = Decimal(o['amount'] or '')
                except InvalidOperation:
                    raise CommandError('fund needs --amount, for example --amount 2500.00.')
                mid = lifecycle.fund_account(account, amount, moved_by_hand=o['moved_by_hand'],
                                             movement_id=o['movement_id'])
                self.stdout.write(f'Moved {amount} {account.currency} into {account.label} (movement {mid}).')
            else:
                swept = lifecycle.close_account(account, moved_by_hand=o['moved_by_hand'],
                                                movement_id=o['movement_id'])
                self.stdout.write(f'Closed {account.label}; swept back {swept} {account.currency}.')
        except lifecycle.LifecycleError as exc:
            raise CommandError(str(exc))
