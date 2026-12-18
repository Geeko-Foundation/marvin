import io
from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from funds import ingest, registry
from funds.base import FundsProvider, IncomingPayment, NotSupported, ProviderError
from funds.models import AccountKind, Direction, EntryStatus, FundAccount, LedgerEntry
from funds.providers.manual import ManualProvider

STATEMENT = (
    'transaction_id,date,account,amount,currency,reference,payer\n'
    'T1,2026-12-01T10:00:00+00:00,DE01,500.00,EUR,EVT0042-7,Acme GmbH\n'
    'T2,2026-12-03,DE01,20.50,EUR,,Anna\n'
    'T3,2026-12-04T09:00:00Z,GB02,75,GBP,thanks,Bob\n'
)


def payment(external_id='T1', account='DE01', amount='10.00', days_ago=1, **kwargs):
    return IncomingPayment(
        provider='manual', external_id=external_id, account_external_id=account, amount=Decimal(amount),
        currency='EUR', occurred_at=timezone.now() - timedelta(days=days_ago), **kwargs,
    )


class ManualProviderTests(SimpleTestCase):
    def test_reads_a_statement_into_common_payments(self):
        provider = ManualProvider()
        self.assertEqual(provider.load(STATEMENT), 3)
        first = provider.list_incoming('DE01', None)
        self.assertEqual([p.external_id for p in first], ['T1', 'T2'])
        self.assertEqual(first[0].payer_reference, 'EVT0042-7')
        self.assertEqual(first[0].amount, Decimal('500.00'))
        self.assertIsNotNone(first[1].occurred_at.tzinfo)  # a bare date is read as UTC
        self.assertEqual(provider.accounts_in_file(), ['DE01', 'GB02'])

    def test_since_filters_older_payments(self):
        provider = ManualProvider()
        provider.load(STATEMENT)
        since = datetime(2026, 12, 2, tzinfo=dt_timezone.utc)
        self.assertEqual([p.external_id for p in provider.list_incoming('DE01', since)], ['T2'])

    def test_bad_statements_are_refused_with_the_line_number(self):
        cases = {
            'transaction_id,date,account,amount\n': 'missing the column',
            'transaction_id,date,account,amount,currency\nT1,2026-12-01,A,abc,EUR\n': 'Line 2',
            'transaction_id,date,account,amount,currency\nT1,2026-12-01,A,-5,EUR\n': 'only credits',
            'transaction_id,date,account,amount,currency\nT1,yesterday,A,5,EUR\n': 'ISO date',
            'transaction_id,date,account,amount,currency\nT1,2026-12-01,A,5,EUR\nT1,2026-12-02,A,6,EUR\n': 'twice',
            'transaction_id,date,account,amount,currency\n,2026-12-01,A,5,EUR\n': 'transaction_id is empty',
        }
        for text, expected in cases.items():
            with self.assertRaises(ProviderError, msg=text) as ctx:
                ManualProvider().load(text)
            self.assertIn(expected, str(ctx.exception))

    def test_it_cannot_do_what_a_file_cannot(self):
        provider = ManualProvider()
        self.assertFalse(provider.can('create_accounts'))
        for call in (
            lambda: provider.get_account('x'), lambda: provider.create_account('a', 'EUR'),
            lambda: provider.move('a', 'b', Decimal('1'), 'EUR', idempotency_key='k'),
        ):
            with self.assertRaises(NotSupported):
                call()


class RegistryTests(SimpleTestCase):
    def tearDown(self):
        registry.reset()

    @override_settings(FUNDS_PROVIDERS=['funds.providers.manual.ManualProvider'])
    def test_loads_providers_from_settings(self):
        registry.reset()
        provider = registry.get_provider('manual')
        self.assertIsInstance(provider, FundsProvider)
        self.assertIsNone(registry.get_provider('nope'))
        self.assertEqual([p.provider_id for p in registry.get_all_providers()], ['manual'])


@override_settings(FUNDS_INBOUND_ENABLED=False)   # these check the held-until-matching behaviour
class IngestTests(TestCase):
    def setUp(self):
        self.jar = FundAccount.objects.create(
            label='Pool EUR 1', kind=AccountKind.POOL, currency='EUR', provider='manual', external_id='DE01',
        )

    def test_a_credit_is_held_on_its_account_and_never_matched_to_an_event(self):
        created = ingest.record([payment(payer_name='Acme', payer_reference='EVT0042-7')])
        entry = created[0]
        self.assertEqual((entry.account, entry.status, entry.direction), (self.jar, EntryStatus.HELD, Direction.IN))
        self.assertEqual(entry.matched_by, ingest.UNMATCHED)
        self.assertEqual(self.jar.balance, Decimal('10.00'))

    def test_repeating_a_payment_creates_nothing(self):
        ingest.record([payment()])
        self.assertEqual(ingest.record([payment()]), [])
        self.assertEqual(LedgerEntry.objects.count(), 1)

    def test_money_for_an_unknown_account_is_kept_visible(self):
        ingest.record([payment(external_id='X', account='UNKNOWN')])
        account = FundAccount.objects.get(external_id='UNKNOWN')
        self.assertEqual(account.kind, AccountKind.SUSPENSE)
        self.assertEqual(account.entries.count(), 1)

    def test_sync_reads_from_slightly_before_the_last_payment_and_remembers_where_it_got_to(self):
        class Fake(FundsProvider):
            provider_id = 'manual'
            seen = []

            def get_account(self, external_id):
                raise NotImplementedError

            def list_incoming(self, account_external_id, since):
                self.seen.append(since)
                return [payment('A', days_ago=3), payment('B', days_ago=2)]

        fake = Fake()
        self.assertEqual(len(ingest.sync_account(fake, self.jar)), 2)
        self.jar.refresh_from_db()
        newest = self.jar.synced_through
        self.assertIsNotNone(newest)
        self.assertEqual(ingest.sync_account(fake, self.jar), [])  # the overlap re-reads, nothing new
        self.assertEqual(fake.seen[1], newest - ingest.OVERLAP)
        self.assertGreater(fake.seen[0], timezone.now() - ingest.FIRST_LOOKBACK - timedelta(minutes=1))


@override_settings(FUNDS_PROVIDERS=['funds.providers.manual.ManualProvider'])
class SyncCommandTests(TestCase):
    def setUp(self):
        registry.reset()
        self.addCleanup(registry.reset)
        import tempfile
        from pathlib import Path
        self.path = Path(tempfile.mkdtemp()) / 'statement.csv'
        self.path.write_text(STATEMENT)

    def run_command(self, *args):
        out = io.StringIO()
        call_command('funds_sync', *args, stdout=out)
        return out.getvalue()

    def test_imports_a_statement_and_a_second_run_adds_nothing(self):
        FundAccount.objects.create(label='Pool', kind=AccountKind.POOL, currency='EUR', provider='manual', external_id='DE01')
        self.assertIn('3 new payment(s)', self.run_command('--provider', 'manual', '--file', str(self.path)))
        self.assertIn('0 new payment(s)', self.run_command('--provider', 'manual', '--file', str(self.path)))
        self.assertEqual(LedgerEntry.objects.filter(status=EntryStatus.HELD).count(), 3)
        self.assertEqual(FundAccount.objects.get(external_id='GB02').kind, AccountKind.SUSPENSE)

    def test_unknown_provider_and_bad_file_are_clear_errors(self):
        with self.assertRaisesMessage(CommandError, 'Unknown provider'):
            self.run_command('--provider', 'nope')
        self.path.write_text('a,b\n1,2\n')
        with self.assertRaisesMessage(CommandError, 'missing the column'):
            self.run_command('--provider', 'manual', '--file', str(self.path))
