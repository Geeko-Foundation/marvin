"""Reconciliation: ledger against provider, with a ledger line for every disagreement and correction."""

from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from funds import lifecycle, reconcile, registry
from funds.base import FundsProvider, NotSupported, ProviderAccount, ProviderError
from funds.models import (
    AccountKind, Direction, EntryStatus, FundAccount, LedgerEntry, ReconciliationRun,
)
from funds.tests import entry, make_user
from profile.groups import GROUP_FINANCE, GROUP_TSP


class Bank(FundsProvider):
    provider_id = 'fake'
    label = 'Fake bank'
    capabilities = frozenset({'move'})

    def __init__(self):
        self.balances, self.usable, self.fail = {}, {}, None

    def get_account(self, external_id):
        if self.fail:
            raise ProviderError(self.fail)
        return ProviderAccount(external_id, '', 'EUR', Decimal(self.balances.get(external_id, '0')),
                               usable=self.usable.get(external_id, True))

    def move(self, *a, **k):
        return 'm'


@override_settings(FUNDS_RECONCILE_SETTLE_SECONDS=0, FUNDS_CLOSE_CHECKS=[])
class ReconcileTests(TestCase):
    def setUp(self):
        registry.reset()
        self.bank = Bank()
        registry.register_provider(self.bank)
        registry._loaded = True
        self.addCleanup(registry.reset)
        self.jar = FundAccount.objects.create(label='Jar', kind=AccountKind.EVENT, currency='EUR',
                                              provider='fake', external_id='j1')
        self.alert = mock.patch('funds.alerts.alert')
        self.alerts = self.alert.start()
        self.addCleanup(self.alert.stop)

    def give(self, amount):
        entry(self.jar, amount, status=EntryStatus.MOVED)

    def test_matching_balances_leave_no_trace_in_the_ledger(self):
        self.give('100.00')
        self.bank.balances['j1'] = '100.00'
        run = reconcile.run_check()
        self.assertEqual((run.lines.count(), run.difference_count), (1, 0))
        self.assertFalse(self.jar.entries.filter(status=EntryStatus.DISAGREEMENT).exists())
        self.assertFalse(self.alerts.called)

    def test_a_difference_writes_a_disagreement_line_with_no_money_and_alerts(self):
        self.give('100.00')
        self.bank.balances['j1'] = '80.00'
        run = reconcile.run_check()
        line = run.lines.get()
        line_entry = self.jar.entries.get(status=EntryStatus.DISAGREEMENT)
        self.assertEqual((line_entry.amount, line_entry.source), (Decimal('0'), 'reconciliation'))
        self.assertIn('ledger 100.00, provider 80.00, difference -20.00', line_entry.description)
        self.assertEqual(self.jar.balance, Decimal('100.00'))     # the ledger itself is untouched
        self.assertEqual(reconcile.line_state(line), 'open')
        self.assertTrue(self.alerts.called)

    def test_the_same_difference_is_recorded_once_and_a_changed_one_supersedes(self):
        self.give('100.00')
        self.bank.balances['j1'] = '80.00'
        first = reconcile.run_check().lines.get()
        again = reconcile.run_check().lines.get()
        self.assertEqual(self.jar.entries.filter(status=EntryStatus.DISAGREEMENT).count(), 1)
        self.bank.balances['j1'] = '70.00'
        newest = reconcile.run_check().lines.get()
        self.assertEqual(self.jar.entries.filter(status=EntryStatus.DISAGREEMENT).count(), 2)
        self.assertEqual(reconcile.line_state(first), 'superseded')
        self.assertEqual(reconcile.line_state(newest), 'open')
        self.assertEqual(self.alerts.call_count, 2)           # not alerted again for the repeat

    def test_a_correction_moves_the_ledger_to_the_provider_and_says_why(self):
        self.give('100.00')
        self.bank.balances['j1'] = '80.00'
        line = reconcile.run_check().lines.get()
        fix = reconcile.correct(line, reason='moved in the Wise app')
        self.assertEqual((fix.direction, fix.amount, fix.status), (Direction.OUT, Decimal('20.00'), EntryStatus.CORRECTED))
        self.assertIn('moved in the Wise app', fix.description)
        self.assertEqual(self.jar.balance, Decimal('80.00'))
        disagreement = self.jar.entries.get(status=EntryStatus.DISAGREEMENT)
        self.assertEqual(fix.movement_id, disagreement.movement_id)       # the two lines are tied together
        self.assertEqual(reconcile.line_state(line), 'corrected')
        self.assertIsNone(reconcile.open_disagreement(self.jar))
        self.assertEqual(reconcile.run_check().difference_count, 0)

    def test_a_correction_upwards_is_money_in(self):
        self.bank.balances['j1'] = '15.00'
        line = reconcile.run_check().lines.get()
        fix = reconcile.correct(line, reason='top-up made in the app')
        self.assertEqual((fix.direction, fix.amount), (Direction.IN, Decimal('15.00')))

    def test_a_correction_needs_a_reason_and_cannot_be_repeated_or_stale(self):
        self.give('100.00')
        self.bank.balances['j1'] = '80.00'
        old = reconcile.run_check().lines.get()
        with self.assertRaisesMessage(reconcile.ReconcileError, 'Say why'):
            reconcile.correct(old, reason='  ')
        self.bank.balances['j1'] = '70.00'
        new = reconcile.run_check().lines.get()
        with self.assertRaisesMessage(reconcile.ReconcileError, 'not the account'):
            reconcile.correct(old, reason='stale')
        reconcile.correct(new, reason='ok')
        with self.assertRaisesMessage(reconcile.ReconcileError, 'already been corrected'):
            reconcile.correct(new, reason='again')

    def test_a_correction_is_for_the_difference_as_it_is_now(self):
        self.give('100.00')
        self.bank.balances['j1'] = '80.00'
        line = reconcile.run_check().lines.get()
        self.bank.balances['j1'] = '75.00'                    # moved again since the check
        fix = reconcile.correct(line, reason='re-read')
        self.assertEqual(fix.amount, Decimal('25.00'))

    def test_a_ledger_that_catches_up_on_its_own_is_closed_with_a_zero_correction(self):
        self.bank.balances['j1'] = '50.00'
        reconcile.run_check()
        self.assertIsNotNone(reconcile.open_disagreement(self.jar))
        self.give('50.00')                                    # the late payment is recorded
        reconcile.run_check()
        closing = self.jar.entries.filter(status=EntryStatus.CORRECTED).get()
        self.assertEqual(closing.amount, Decimal('0'))
        self.assertIn('nothing to correct', closing.description)
        self.assertIsNone(reconcile.open_disagreement(self.jar))

    def test_main_balances_are_not_compared_and_unreadable_accounts_are_noted(self):
        FundAccount.objects.create(label='Main', kind=AccountKind.MAIN, currency='EUR', provider='fake', external_id='m')
        self.assertEqual(reconcile.run_check().lines.count(), 1)       # only the jar
        self.bank.fail = 'down'
        run = reconcile.run_check()
        self.assertEqual(run.lines.count(), 0)
        self.assertIn('could not be read', run.notes)

    def test_a_provider_that_cannot_report_a_balance_is_skipped_with_a_note(self):
        with mock.patch.object(self.bank, 'get_account', side_effect=NotSupported('no')):
            run = reconcile.run_check()
        self.assertEqual(run.lines.count(), 0)
        self.assertIn('cannot report a balance', run.notes)

    def test_pool_money_not_swept_and_unusable_accounts_are_reported(self):
        pool = FundAccount.objects.create(label='Pool EUR 01', kind=AccountKind.POOL, currency='EUR',
                                          provider='fake', external_id='p1')
        entry(pool, '30.00', status=EntryStatus.MATCHED)
        self.bank.balances['p1'] = '30.00'
        self.bank.usable['j1'] = False
        run = reconcile.run_check()
        self.assertIn('should have been swept', run.notes)
        self.assertIn('cannot be used through its API', run.notes)
        self.assertTrue(any('cannot be used' in call.args[0] or 'cannot be used' in call.args[1]
                            for call in self.alerts.call_args_list))

    def test_closing_an_account_is_refused_while_a_disagreement_is_open(self):
        owner = User.objects.create_user('o', 'o@example.org', 'pw')
        self.jar.owner_type = ContentType.objects.get_for_model(User)
        self.jar.owner_id = owner.pk
        self.jar.save()
        self.bank.balances['j1'] = '5.00'
        line = reconcile.run_check().lines.get()
        with self.assertRaisesMessage(lifecycle.LifecycleError, 'disagrees with the provider'):
            lifecycle.close_account(self.jar)
        reconcile.correct(line, reason='fixed')
        main = FundAccount.objects.create(label='Main', kind=AccountKind.MAIN, currency='EUR', provider='fake', external_id='m')
        lifecycle.close_account(self.jar, moved_by_hand=True)


@override_settings(FUNDS_RECONCILE_SETTLE_SECONDS=0)
class NotificationCheckTests(TestCase):
    def setUp(self):
        registry.reset()
        self.bank = Bank()
        registry.register_provider(self.bank)
        registry._loaded = True
        self.addCleanup(registry.reset)
        self.jar = FundAccount.objects.create(label='Jar', kind=AccountKind.EVENT, currency='EUR',
                                              provider='fake', external_id='j1')
        p = mock.patch('funds.alerts.alert')
        self.alerts = p.start()
        self.addCleanup(p.stop)

    def test_a_healthy_balance_leaves_nothing_behind(self):
        self.assertEqual(reconcile.check_accounts('fake', ['j1']), [])
        self.assertFalse(ReconciliationRun.objects.exists())

    def test_a_difference_is_recorded_once_with_a_run_and_an_alert(self):
        self.bank.balances['j1'] = '9.00'
        self.assertEqual(len(reconcile.check_accounts('fake', ['j1'])), 1)
        self.assertEqual(ReconciliationRun.objects.get().notes, 'Checked when the provider reported a balance change.')
        self.assertEqual(reconcile.check_accounts('fake', ['j1']), [])    # the same difference is not re-recorded
        self.assertEqual(self.jar.entries.filter(status=EntryStatus.DISAGREEMENT).count(), 1)

    def test_only_the_named_balances_are_checked_and_a_star_means_all(self):
        self.bank.balances['j1'] = '9.00'
        self.assertEqual(reconcile.check_accounts('fake', ['other']), [])
        self.assertEqual(len(reconcile.check_accounts('fake', ['*'])), 1)

    def test_a_disagreement_that_healed_is_closed_by_the_next_notification(self):
        self.bank.balances['j1'] = '9.00'
        reconcile.check_accounts('fake', ['j1'])
        entry(self.jar, '9.00', status=EntryStatus.MOVED)
        reconcile.check_accounts('fake', ['j1'])
        self.assertIsNone(reconcile.open_disagreement(self.jar))

    @override_settings(FUNDS_RECONCILE_SETTLE_SECONDS=3)
    def test_a_difference_waits_before_it_is_believed(self):
        self.bank.balances['j1'] = '9.00'
        with mock.patch('funds.reconcile.time.sleep') as sleep:
            reconcile.check_accounts('fake', ['j1'])
        sleep.assert_called_once_with(3)


@override_settings(FUNDS_RECONCILE_SETTLE_SECONDS=0)
class ReconcileScreenTests(TestCase):
    def setUp(self):
        registry.reset()
        self.bank = Bank()
        registry.register_provider(self.bank)
        registry._loaded = True
        self.addCleanup(registry.reset)
        self.jar = FundAccount.objects.create(label='Jar', kind=AccountKind.EVENT, currency='EUR',
                                              provider='fake', external_id='j1')
        p = mock.patch('funds.alerts.alert')
        p.start()
        self.addCleanup(p.stop)
        self.finance = make_user('fin', GROUP_FINANCE)
        self.committee = make_user('com', GROUP_TSP)

    def test_finance_checks_now_then_corrects_with_a_reason(self):
        self.bank.balances['j1'] = '12.00'
        self.client.force_login(self.finance)
        resp = self.client.post(reverse('funds:reconcile_now'), follow=True)
        self.assertContains(resp, 'Correct the ledger')
        self.assertContains(resp, 'difference(s) found')
        line = ReconciliationRun.objects.get().lines.get()
        bad = self.client.post(reverse('funds:reconcile_correct', args=[line.pk]), {'reason': ''}, follow=True)
        self.assertContains(bad, 'Say why the ledger is being corrected')
        ok = self.client.post(reverse('funds:reconcile_correct', args=[line.pk]), {'reason': 'moved in app'}, follow=True)
        self.assertContains(ok, 'Ledger corrected')
        self.assertContains(ok, 'Corrected')
        self.assertEqual(self.jar.balance, Decimal('12.00'))
        account_page = self.client.get(reverse('funds:account', args=[self.jar.pk]))
        self.assertContains(account_page, 'Disagreement')
        self.assertContains(account_page, 'Correction')

    def test_only_finance_can_check_or_correct(self):
        self.client.force_login(self.committee)
        self.assertEqual(self.client.post(reverse('funds:reconcile_now')).status_code, 403)
        self.assertEqual(self.client.post(reverse('funds:reconcile_correct', args=[1]), {'reason': 'x'}).status_code, 403)
        page = self.client.get(reverse('funds:reconciliation'))
        self.assertNotContains(page, 'Check now')

    def test_the_command_runs_when_due_and_skips_when_not(self):
        from io import StringIO
        out = StringIO()
        call_command('funds_reconcile', '--if-due', stdout=out)
        self.assertEqual(ReconciliationRun.objects.count(), 1)
        call_command('funds_reconcile', '--if-due', stdout=out)
        self.assertEqual(ReconciliationRun.objects.count(), 1)
        self.assertIn('Not due yet', out.getvalue())
        call_command('funds_reconcile', stdout=out)
        self.assertEqual(ReconciliationRun.objects.count(), 2)
