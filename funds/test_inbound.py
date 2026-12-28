"""Matching and sweeping inbound money (T8, T9). Uses a fake provider; nothing here talks to a bank."""

from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from funds import ingest, lifecycle, matching, registry, sweep
from funds.base import Conversion, FundsProvider, IncomingPayment, ProviderAccount, ProviderError
from funds.models import (
    AccountKind, Direction, EntryStatus, FundAccount, InboundAssignment, LedgerEntry, ReconciliationRun,
)


class Bank(FundsProvider):
    provider_id = 'fake'
    label = 'Fake bank'
    capabilities = frozenset({'move', 'convert'})

    def __init__(self):
        self.moves, self.conversions, self.fail = {}, {}, None

    def get_account(self, external_id):
        return ProviderAccount(external_id, '', 'EUR', Decimal('0'))

    def move(self, source_id, target_id, amount, currency, *, idempotency_key):
        if self.fail:
            raise ProviderError(self.fail)
        self.moves.setdefault(idempotency_key, (source_id, target_id, amount))
        return idempotency_key

    def convert(self, source_id, target_id, amount, source_currency, target_currency, *, idempotency_key):
        if self.fail:
            raise ProviderError(self.fail)
        self.conversions.setdefault(idempotency_key, amount)
        return Conversion(f'c-{idempotency_key}', amount, source_currency, (amount * Decimal('0.9')).quantize(Decimal('0.01')),
                          target_currency, Decimal('0.9'), Decimal('0.50'))


class ReferenceTests(TestCase):
    def test_table_of_references(self):
        good = matching.reference_for(type('E', (), {'pk': 42})())
        self.assertEqual(good, 'EVT0042-2')
        table = [
            ('EVT0042-2', {42}),
            ('evt0042-2', {42}),                    # case
            ('EVT 0042 2', {42}),                   # spaces
            ('EVT-0042-2', {42}),                   # dashes
            ('Donation EVT0042-2 thanks', {42}),    # inside text
            ('EVT0042-3', set()),                   # wrong check digit
            ('EVT0042', set()),                     # no check digit
            ('EVT0042-2 123', set()),               # digits run on, so it is not a clean code
            ('', set()),
            ('EVT0042-2 and EVT0043-0', {42, 43}),  # two events
        ]
        for text, expected in table:
            with self.subTest(text=text):
                self.assertEqual(matching.codes_in(text), expected)

    def test_a_single_wrong_or_swapped_digit_is_caught(self):
        for pk in (1, 12, 87, 1234, 9999):
            check = matching.check_digit(pk)
            for wrong in range(10):
                if wrong != check:
                    self.assertEqual(matching.codes_in(f'EVT{pk:04d}-{wrong}'), set())
        self.assertEqual(matching.codes_in(f'EVT{12:04d}-{matching.check_digit(12)}'), {12})
        self.assertNotEqual(matching.check_digit(12), matching.check_digit(21))


class Base(TestCase):
    def setUp(self):
        registry.reset()
        self.bank = Bank()
        registry.register_provider(self.bank)
        registry._loaded = True
        self.addCleanup(registry.reset)
        self.event = User.objects.create_user('ev', 'e@example.org', 'pw')
        self.other = User.objects.create_user('ev2', 'e2@example.org', 'pw')
        self.ct = ContentType.objects.get_for_model(User)
        self.jar = self.event_account(self.event, 'j-ev')
        self.other_jar = self.event_account(self.other, 'j-ev2')
        self.pool = FundAccount.objects.create(label='Pool EUR 1', kind=AccountKind.POOL, currency='EUR',
                                               provider='fake', external_id='pool1')
        self.shared = FundAccount.objects.create(label='Shared EUR', kind=AccountKind.SHARED_INTAKE, currency='EUR',
                                                 provider='fake', external_id='shared')
        self.now = timezone.now()

    def event_account(self, owner, external_id, currency='EUR'):
        return FundAccount.objects.create(
            label=f'{owner}', kind=AccountKind.EVENT, currency=currency, provider='fake',
            external_id=external_id, owner_type=self.ct, owner_id=owner.pk)

    def assign(self, owner, start=-1, end=10):
        return InboundAssignment.objects.create(
            account=self.pool, owner_type=self.ct, owner_id=owner.pk, owner_label=str(owner),
            valid_from=self.now + timedelta(days=start), valid_until=self.now + timedelta(days=end),
            quarantine_until=self.now + timedelta(days=end + 45))

    def ref(self, owner):
        return matching.reference_for(owner)

    def pay(self, account, reference, amount='100.00', ext='t1', currency='EUR', at=None):
        return IncomingPayment(
            provider='fake', external_id=ext, account_external_id=account.external_id, amount=Decimal(amount),
            currency=currency, occurred_at=at or self.now, payer_name='Donor', payer_reference=reference)


class MatchingTests(Base):
    def test_pool_needs_window_and_agreeing_reference(self):
        self.assign(self.event)
        result = matching.match(self.pool, self.now, self.ref(self.event))
        self.assertEqual(result.event_account, self.jar)

    def test_pool_holds_a_missing_conflicting_or_late_payment(self):
        self.assign(self.event, start=-10, end=-1)         # window ended yesterday
        self.assertIsNone(matching.match(self.pool, self.now, self.ref(self.event)).event_account)
        self.assign(self.event)
        self.assertIsNone(matching.match(self.pool, self.now, '').event_account)
        self.assertIsNone(matching.match(self.pool, self.now, self.ref(self.other)).event_account)
        self.assertIsNone(matching.match(self.pool, self.now, 'EVT9999-4').event_account)

    def test_pool_holds_a_payment_from_before_its_window(self):
        self.assign(self.event, start=1, end=10)
        self.assertIsNone(matching.match(self.pool, self.now, self.ref(self.event)).event_account)

    def test_a_reused_account_cannot_misattribute_a_late_payment_from_the_previous_event(self):
        self.assign(self.event, start=-60, end=-20)
        self.assign(self.other, start=-10, end=10)
        late = self.now - timedelta(days=5)   # inside the new window but quoting the old event
        self.assertIsNone(matching.match(self.pool, late, self.ref(self.event)).event_account)
        self.assertEqual(matching.match(self.pool, late, self.ref(self.other)).event_account, self.other_jar)

    def test_shared_intake_needs_exactly_one_valid_open_code(self):
        self.assertEqual(matching.match(self.shared, self.now, self.ref(self.other)).event_account, self.other_jar)
        for ref in ('', 'EVT0042-0', f'{self.ref(self.event)} {self.ref(self.other)}', 'EVT0099-2'):
            with self.subTest(ref=ref):
                self.assertIsNone(matching.match(self.shared, self.now, ref).event_account)

    def test_shared_intake_holds_a_code_for_a_closed_event(self):
        self.other_jar.is_active = False
        self.other_jar.save()
        self.assertIsNone(matching.match(self.shared, self.now, self.ref(self.other)).event_account)

    def test_other_accounts_never_match(self):
        self.assertIsNone(matching.match(self.jar, self.now, self.ref(self.event)).event_account)


@override_settings(FUNDS_INBOUND_ENABLED=True, FUNDS_SWEEP_RUN_LIMIT={})
class IngestMatchingTests(Base):
    def test_a_matched_payment_is_allocated_and_a_bad_one_is_held(self):
        ingest.record([self.pay(self.shared, self.ref(self.event), ext='a'), self.pay(self.shared, '', ext='b')])
        a, b = LedgerEntry.objects.get(external_id='a'), LedgerEntry.objects.get(external_id='b')
        self.assertEqual((a.status, a.allocated_to, a.matched_by), (EntryStatus.MATCHED, self.jar, 'Reference on shared intake'))
        self.assertEqual((b.status, b.allocated_to), (EntryStatus.HELD, None))
        self.assertIn('No valid event reference', b.matched_by)

    def test_a_repeated_payment_is_recorded_once(self):
        payment = self.pay(self.shared, self.ref(self.event))
        ingest.record([payment])
        ingest.record([payment])
        self.assertEqual(LedgerEntry.objects.count(), 1)

    @override_settings(FUNDS_INBOUND_ENABLED=False)
    def test_nothing_is_matched_while_inbound_is_off(self):
        ingest.record([self.pay(self.shared, self.ref(self.event))])
        entry = LedgerEntry.objects.get()
        self.assertEqual((entry.status, entry.allocated_to), (EntryStatus.HELD, None))


@override_settings(FUNDS_INBOUND_ENABLED=True, FUNDS_SWEEP_RUN_LIMIT={})
class SweepTests(Base):
    def receive(self, amount='100.00', ext='t1', account=None, owner=None, currency='EUR'):
        account = account or self.shared
        ingest.record([self.pay(account, self.ref(owner or self.event), amount, ext, currency)])
        return LedgerEntry.objects.get(external_id=ext)

    def test_a_clean_sweep_empties_the_pool_and_fills_the_event_account(self):
        self.receive()
        report = sweep.sweep_pending()
        self.assertTrue(report.clean)
        self.assertEqual(len(report.swept), 1)
        self.assertEqual(self.shared.balance, Decimal('0'))
        self.assertEqual(self.jar.balance, Decimal('100.00'))
        self.assertEqual(len(self.bank.moves), 1)

    def test_running_again_never_moves_money_twice(self):
        self.receive()
        sweep.sweep_pending()
        again = sweep.sweep_pending()
        self.assertEqual(again.swept, [])
        self.assertEqual(self.jar.balance, Decimal('100.00'))
        self.assertEqual(len(self.bank.moves), 1)
        # Even a direct retry of the same credit does nothing.
        entry = LedgerEntry.objects.get(external_id='t1')
        self.assertFalse(sweep.sweep_entry(entry))

    def test_a_failed_sweep_leaves_the_money_visible_and_alerts(self):
        self.receive()
        self.bank.fail = 'declined'
        with mock.patch('profile.services.push_notifications.send_push_to_group') as push:
            report = sweep.sweep_pending()
        self.assertFalse(report.clean)
        self.assertEqual(self.shared.balance, Decimal('100.00'))
        self.assertEqual(self.jar.balance, Decimal('0'))
        self.assertEqual(push.call_count, 2)   # finance and the committee
        # The next run, once the bank is back, finishes it.
        self.bank.fail = None
        self.assertEqual(len(sweep.sweep_pending().swept), 1)
        self.assertEqual(self.shared.balance, Decimal('0'))

    def test_a_closed_event_account_is_not_swept_into(self):
        self.receive()
        self.jar.is_active = False
        self.jar.save()
        with mock.patch('profile.services.push_notifications.send_push_to_group'):
            report = sweep.sweep_pending()
        self.assertEqual(len(report.failed), 1)
        self.assertEqual(self.shared.balance, Decimal('100.00'))

    @override_settings(FUNDS_CLOSE_CHECKS=[])
    def test_an_account_with_a_donation_on_its_way_cannot_be_closed(self):
        self.receive()
        with self.assertRaisesMessage(lifecycle.LifecycleError, 'a donation of 100.00 EUR'):
            lifecycle.close_account(self.jar)
        self.jar.refresh_from_db()
        self.assertTrue(self.jar.is_active)
        # Another event's account is not held up by it.
        self.assertEqual(lifecycle.close_account(self.other_jar), Decimal('0'))

    def usd_event(self):
        owner = User.objects.create_user('ev3', 'e3@example.org', 'pw')
        return owner, self.event_account(owner, 'j-usd', currency='USD')

    def test_other_currencies_are_converted_and_the_rate_and_fee_recorded(self):
        owner, usd = self.usd_event()
        self.receive('100.00', owner=owner)
        sweep.sweep_pending()
        row = LedgerEntry.objects.get(account=usd, direction=Direction.IN)
        self.assertEqual((row.amount, row.currency), (Decimal('90.00'), 'USD'))
        self.assertEqual((row.original_amount, row.original_currency, row.rate, row.fee),
                         (Decimal('100.00'), 'EUR', Decimal('0.900000'), Decimal('0.50')))
        out = LedgerEntry.objects.get(movement_id=row.movement_id, direction=Direction.OUT)
        self.assertEqual((out.account, out.amount), (self.shared, Decimal('100.00')))
        self.assertEqual(self.shared.balance, Decimal('0'))
        sweep.sweep_pending()
        self.assertEqual(len(self.bank.conversions), 1)   # a second run converts nothing

    def test_a_provider_that_cannot_convert_leaves_the_money_and_alerts(self):
        owner, usd = self.usd_event()
        self.receive('10.00', owner=owner)
        Bank.capabilities = frozenset({'move'})
        self.addCleanup(setattr, Bank, 'capabilities', frozenset({'move', 'convert'}))
        with mock.patch('profile.services.push_notifications.send_push_to_group') as push:
            report = sweep.sweep_pending()
        self.assertEqual(len(report.failed), 1)
        self.assertEqual(self.shared.balance, Decimal('10.00'))
        self.assertEqual(usd.balance, Decimal('0'))
        self.assertTrue(push.called)

    def test_the_run_limit_caps_what_one_run_moves(self):
        self.receive('40.00', ext='a')
        self.receive('40.00', ext='b')
        self.receive('40.00', ext='c')
        with override_settings(FUNDS_SWEEP_RUN_LIMIT={'EUR': 100}):
            report = sweep.sweep_pending()
        self.assertEqual((len(report.swept), len(report.skipped)), (2, 1))
        self.assertEqual(self.shared.balance, Decimal('40.00'))

    def test_a_dry_run_moves_nothing(self):
        self.receive()
        report = sweep.sweep_pending(dry_run=True)
        self.assertEqual(len(report.would_sweep), 1)
        self.assertEqual(self.bank.moves, {})
        self.assertEqual(self.jar.balance, Decimal('0'))

    def test_the_weekly_run_sweeps_when_the_weekly_check_is_due(self):
        self.receive()
        check = ReconciliationRun.objects.create(ran_at=timezone.now())
        call_command('funds_sweep', '--if-due')
        self.assertEqual(self.jar.balance, Decimal('0'))
        check.ran_at -= timedelta(days=7)
        check.save()
        call_command('funds_sweep', '--if-due')
        self.assertEqual(self.jar.balance, Decimal('100.00'))

    def test_housekeeping_sweeps_before_the_check_that_marks_the_week_as_done(self):
        unit = (settings.BASE_DIR / 'marvin-housekeeping.service').read_text()
        self.assertLess(unit.index('manage.py funds_sweep --if-due'), unit.index('manage.py funds_reconcile --if-due'))

    @override_settings(FUNDS_INBOUND_ENABLED=False)
    def test_nothing_sweeps_while_inbound_is_off(self):
        self.assertEqual(sweep.sweep_pending().swept, [])
        with self.assertRaises(CommandError):
            call_command('funds_sweep')

    def test_held_money_is_never_swept(self):
        ingest.record([self.pay(self.shared, '', ext='h')])
        self.assertEqual(sweep.sweep_pending().swept, [])
        self.assertEqual(self.shared.balance, Decimal('100.00'))

    def test_the_command_reports_and_fails_loudly(self):
        self.receive()
        call_command('funds_sweep', '--dry-run')
        self.assertEqual(self.jar.balance, Decimal('0'))
        call_command('funds_sweep')
        self.assertEqual(self.jar.balance, Decimal('100.00'))
