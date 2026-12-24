import ast
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from funds.models import (
    AccountKind, AppendOnlyError, Direction, EntryStatus, FundAccount, InboundAssignment,
    LedgerEntry, ReconciliationLine, ReconciliationRun,
)
from profile.groups import GROUP_FINANCE, GROUP_REQUESTER, GROUP_TSP, ensure_groups
from django.contrib.contenttypes.models import ContentType


def make_user(name, group):
    ensure_groups()
    user = User.objects.create_user(name, f'{name}@example.org', 'pw')
    user.groups.add(Group.objects.get(name=group))
    return user


def entry(account, amount, direction=Direction.IN, **kwargs):
    kwargs.setdefault('occurred_at', timezone.now())
    return LedgerEntry.objects.create(
        account=account, direction=direction, amount=Decimal(amount), currency=account.currency, **kwargs,
    )


class IndependenceTests(TestCase):
    def test_funds_never_imports_tsp_or_wise_code(self):
        """funds must stay host-independent and provider-neutral (see CLAUDE.md)."""
        offenders = []
        for path in Path(__file__).parent.rglob('*.py'):
            if path.name == 'tests.py' or 'migrations' in path.parts:
                continue
            for node in ast.walk(ast.parse(path.read_text())):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or '']
                for name in names:
                    if name.split('.')[0] == 'tsp' or 'wise' in name.lower():
                        offenders.append(f'{path.name}: {name}')
        self.assertEqual(offenders, [])


class LedgerTests(TestCase):
    def setUp(self):
        self.account = FundAccount.objects.create(label='EVT0042 Conf', kind=AccountKind.EVENT, currency='EUR')

    def test_balance_is_in_minus_out(self):
        entry(self.account, '100.00')
        entry(self.account, '30.50', Direction.OUT)
        self.assertEqual(self.account.balance, Decimal('69.50'))

    def test_entries_cannot_be_changed_or_deleted(self):
        row = entry(self.account, '10.00')
        row.amount = Decimal('99.00')
        with self.assertRaises(AppendOnlyError):
            row.save()
        with self.assertRaises(AppendOnlyError):
            row.delete()
        with self.assertRaises(AppendOnlyError):
            LedgerEntry.objects.all().update(amount=1)
        with self.assertRaises(AppendOnlyError):
            LedgerEntry.objects.all().delete()

    def test_a_repeated_provider_id_is_refused(self):
        from django.db import IntegrityError, transaction
        entry(self.account, '10.00', provider='x', external_id='tr-1')
        with self.assertRaises(IntegrityError), transaction.atomic():
            entry(self.account, '10.00', provider='x', external_id='tr-1')

    def test_rows_without_an_external_id_do_not_clash(self):
        entry(self.account, '10.00')
        entry(self.account, '10.00')
        self.assertEqual(self.account.entries.count(), 2)


class AccessTests(TestCase):
    def test_anonymous_is_sent_to_sign_in(self):
        response = self.client.get(reverse('funds:overview'))
        self.assertEqual(response.status_code, 302)

    def test_requesters_never_reach_any_page(self):
        # An unfinished requester is sent to onboarding first; a finished one gets 403.
        self.client.force_login(make_user('rita', GROUP_REQUESTER))
        account = FundAccount.objects.create(label='J', kind=AccountKind.EVENT, currency='EUR')
        for url in (
            reverse('funds:overview'), reverse('funds:suspense'), reverse('funds:pool'),
            reverse('funds:reconciliation'), reverse('funds:account', args=[account.pk]),
        ):
            self.assertIn(self.client.get(url).status_code, (302, 403), url)

    def test_finance_and_committee_can_open_pages(self):
        for name, group in (('fin', GROUP_FINANCE), ('tom', GROUP_TSP)):
            self.client.force_login(make_user(name, group))
            for name_ in ('overview', 'suspense', 'pool', 'reconciliation'):
                self.assertEqual(self.client.get(reverse(f'funds:{name_}')).status_code, 200, name_)


class ScreenTests(TestCase):
    def setUp(self):
        self.client.force_login(make_user('fin', GROUP_FINANCE))
        self.event = FundAccount.objects.create(label='EVT0042 Conf', kind=AccountKind.EVENT, currency='EUR')
        self.chf = FundAccount.objects.create(label='EVT0040 Zurich', kind=AccountKind.EVENT, currency='CHF')
        self.suspense = FundAccount.objects.create(label='Suspense', kind=AccountKind.SUSPENSE, currency='EUR')

    def test_overview_never_adds_across_currencies(self):
        entry(self.event, '1000.00')
        entry(self.chf, '500.00')
        response = self.client.get(reverse('funds:overview'))
        self.assertEqual(response.context['jar_totals'], [('CHF', Decimal('500.00')), ('EUR', Decimal('1000.00'))])

    def test_overview_shows_overdrawn_jar(self):
        entry(self.event, '50.00', Direction.OUT)
        self.assertContains(self.client.get(reverse('funds:overview')), 'Overdrawn')

    def test_suspense_lists_held_money_oldest_first_with_age_levels(self):
        now = timezone.now()
        entry(self.suspense, '10.00', status=EntryStatus.HELD, occurred_at=now - timedelta(days=40), payer_name='Old')
        entry(self.suspense, '20.00', status=EntryStatus.HELD, occurred_at=now - timedelta(days=22), payer_name='Mid')
        entry(self.suspense, '30.00', status=EntryStatus.HELD, occurred_at=now - timedelta(days=2), payer_name='New')
        rows = self.client.get(reverse('funds:suspense')).context['rows']
        self.assertEqual([r['entry'].payer_name for r in rows], ['Old', 'Mid', 'New'])
        self.assertEqual([r['level'] for r in rows], ['error', 'warning', 'ghost'])

    def test_assigned_money_leaves_suspense(self):
        held = entry(self.suspense, '10.00', status=EntryStatus.HELD)
        entry(self.suspense, '10.00', Direction.OUT, reversal_of=held, status=EntryStatus.MOVED)
        self.assertEqual(self.client.get(reverse('funds:suspense')).context['rows'], [])

    def test_account_page_marks_reversed_entries(self):
        original = entry(self.event, '40.00')
        entry(self.event, '40.00', Direction.OUT, reversal_of=original)
        entries = self.client.get(reverse('funds:account', args=[self.event.pk])).context['entries']
        self.assertEqual(sorted(e.reversed for e in entries), [False, True])

    def test_pool_slot_states(self):
        now = timezone.now()
        ct = ContentType.objects.get_for_model(User)
        used = FundAccount.objects.create(label='Pool EUR 1', kind=AccountKind.POOL, currency='EUR')
        quar = FundAccount.objects.create(label='Pool EUR 2', kind=AccountKind.POOL, currency='EUR')
        free = FundAccount.objects.create(label='Pool EUR 3', kind=AccountKind.POOL, currency='EUR')
        InboundAssignment.objects.create(
            account=used, owner_type=ct, owner_id=1, owner_label='A', valid_from=now - timedelta(days=5),
            valid_until=now + timedelta(days=5), quarantine_until=now + timedelta(days=50),
        )
        InboundAssignment.objects.create(
            account=quar, owner_type=ct, owner_id=2, owner_label='B', valid_from=now - timedelta(days=60),
            valid_until=now - timedelta(days=10), quarantine_until=now + timedelta(days=35),
        )
        InboundAssignment.objects.create(
            account=free, owner_type=ct, owner_id=3, owner_label='C', valid_from=now - timedelta(days=200),
            valid_until=now - timedelta(days=150), quarantine_until=now - timedelta(days=105),
        )
        eur = self.client.get(reverse('funds:pool')).context['sections'][0]
        self.assertEqual(eur['currency'], 'EUR')
        self.assertEqual([s['state'] for s in eur['slots']], ['used', 'quarantine', 'free'])
        self.assertEqual(eur['counts'], {'used': 1, 'quarantine': 1, 'holding': 0, 'free': 8})

    def test_pool_shows_only_currencies_that_have_a_pool_and_are_inbound(self):
        page = self.client.get(reverse('funds:pool'))
        self.assertEqual(page.context['sections'], [])
        self.assertContains(page, 'There are no inbound accounts yet')
        FundAccount.objects.create(label='Pool GBP 1', kind=AccountKind.POOL, currency='GBP')
        FundAccount.objects.create(label='Pool CHF 1', kind=AccountKind.POOL, currency='CHF')
        currencies = [s['currency'] for s in self.client.get(reverse('funds:pool')).context['sections']]
        self.assertEqual(currencies, ['GBP'])

    def test_the_pool_tab_is_always_there_and_the_empty_page_offers_to_create_one(self):
        tab = f'href="{reverse("funds:pool")}"'
        self.assertContains(self.client.get(reverse('funds:overview')), tab)
        page = self.client.get(reverse('funds:pool'))
        self.assertContains(page, 'There are no inbound accounts yet')

    def test_only_finance_sees_the_create_button(self):
        self.client.force_login(make_user('fin2', GROUP_FINANCE))
        self.assertContains(self.client.get(reverse('funds:pool')), 'Create Inbound Funding Pool')
        self.client.force_login(make_user('com2', GROUP_TSP))
        self.assertNotContains(self.client.get(reverse('funds:pool')), 'Create Inbound Funding Pool')
        self.assertEqual(self.client.get(reverse('funds:pool_create')).status_code, 403)

    def test_reconciliation_flags_difference(self):
        run = ReconciliationRun.objects.create(ran_at=timezone.now())
        ReconciliationLine.objects.create(
            run=run, account=self.event, ledger_balance=Decimal('100'), provider_balance=Decimal('87.60'),
        )
        response = self.client.get(reverse('funds:reconciliation'))
        self.assertEqual(response.context['selected'].difference_count, 1)
        self.assertContains(response, '-12.40')

    def test_overview_shows_warning_for_latest_difference(self):
        run = ReconciliationRun.objects.create(ran_at=timezone.now())
        ReconciliationLine.objects.create(
            run=run, account=self.event, ledger_balance=Decimal('100'), provider_balance=Decimal('90'),
        )
        self.assertContains(self.client.get(reverse('funds:overview')), 'found 1 difference')


class NavTests(TestCase):
    def test_funding_entry_shows_for_committee_and_finance_not_requesters(self):
        link = reverse('funds:overview')
        for name, group, shown in (
            ('fin', GROUP_FINANCE, True), ('tom', GROUP_TSP, True), ('rita', GROUP_REQUESTER, False),
        ):
            self.client.force_login(make_user(name, group))
            html = self.client.get(reverse('dashboard')).content.decode()
            self.assertEqual(f'href="{link}"' in html, shown, name)


class EventCardTests(TestCase):
    """The host's event card asks funds for the jar; funds never imports the host."""

    def setUp(self):
        from datetime import date
        from tsp.models import Event
        self.event = Event.objects.create(
            name='Conf', location='Nuremberg', start_date=date(2027, 3, 1), end_date=date(2027, 3, 3),
        )
        self.ct = ContentType.objects.get_for_model(Event)

    def jar(self):
        return FundAccount.objects.create(
            label='EVT Conf', kind=AccountKind.EVENT, currency='EUR', owner_type=self.ct, owner_id=self.event.pk,
        )

    def test_card_shows_balance_to_committee_and_links_to_the_jar(self):
        jar = self.jar()
        entry(jar, '250.00')
        self.client.force_login(make_user('tom', GROUP_TSP))
        html = self.client.get(reverse('event_list')).content.decode()
        self.assertIn('250.00 EUR', html)
        self.assertIn(reverse('funds:owner', args=['tsp', 'event', self.event.pk]), html)

    def test_card_says_no_event_account_yet(self):
        self.client.force_login(make_user('fin', GROUP_FINANCE))
        self.assertContains(self.client.get(reverse('event_list')), 'no event account yet')

    def test_requesters_see_nothing_about_funds(self):
        self.jar()
        user = make_user('rita', GROUP_REQUESTER)
        self.client.force_login(user)
        response = self.client.get(reverse('event_list'))
        if response.status_code == 200:  # an unfinished requester is sent to onboarding instead
            self.assertNotContains(response, 'In the jar')

    def test_owner_link_goes_to_the_event_account_or_explains_there_is_none(self):
        self.client.force_login(make_user('fin', GROUP_FINANCE))
        url = reverse('funds:owner', args=['tsp', 'event', self.event.pk])
        self.assertContains(self.client.get(url), 'no event account yet')
        jar = self.jar()
        self.assertRedirects(self.client.get(url), reverse('funds:account', args=[jar.pk]))

    def test_owner_link_404s_for_an_unknown_object(self):
        self.client.force_login(make_user('fin', GROUP_FINANCE))
        self.assertEqual(self.client.get(reverse('funds:owner', args=['tsp', 'event', 99999])).status_code, 404)
        self.assertEqual(self.client.get(reverse('funds:owner', args=['nope', 'nothing', 1])).status_code, 404)


# ---- T6: event account lifecycle ---------------------------------------------------------------

from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings

from funds import lifecycle, registry
from funds.base import FundsProvider, ProviderAccount, ProviderError


class FakeProvider(FundsProvider):
    provider_id = 'fake'
    label = 'Fake bank'
    capabilities = frozenset({'create_accounts', 'move'})

    def __init__(self):
        self.moves, self.created = {}, {}
        self.listed = [
            ProviderAccount('s-eur', 'EUR', 'EUR', Decimal('1200.00'), standard=True),
            ProviderAccount('s-usd', 'USD', 'USD', Decimal('5.00'), standard=True),
            ProviderAccount('jar-1', 'a jar', 'EUR', Decimal('0'), standard=False),
        ]

    def list_accounts(self):
        return self.listed

    def get_account(self, external_id):
        return ProviderAccount(external_id, '', 'EUR', Decimal('0'))

    def create_account(self, label, currency, *, receives_payments=False, idempotency_key=''):
        acct = self.created.setdefault(idempotency_key, ProviderAccount(f'j{len(self.created) + 1}', label, currency, Decimal('0')))
        return acct

    def move(self, source_id, target_id, amount, currency, *, idempotency_key):
        self.moves.setdefault(idempotency_key, (source_id, target_id, amount))
        return f'm-{idempotency_key}'


def host_name(owner, currency):
    return f'XX-{currency}: custom'


def no_blockers(owner):
    return []


def a_blocker(owner):
    return ['2 request(s) are approved']


@override_settings(FUNDS_CLOSE_CHECKS=[f'{__name__}.no_blockers'], FUNDS_ACCOUNT_NAME='')
class LifecycleTests(TestCase):
    def setUp(self):
        registry.reset()
        self.provider = FakeProvider()
        registry.register_provider(self.provider)
        registry._loaded = True
        self.addCleanup(registry.reset)
        # Any saved model will do as a host; a user stands in for an event.
        self.owner = User.objects.create_user('evt', 'e@example.org', 'pw')
        self.main = FundAccount.objects.create(
            label='Main EUR', kind=AccountKind.MAIN, currency='EUR', provider='fake', external_id='main')

    def opened(self):
        return lifecycle.open_account(self.owner, provider_id='fake', currency='EUR')

    def test_open_creates_a_named_jar_and_only_one_open_jar(self):
        account = self.opened()
        self.assertEqual(account.label, f'EVT{self.owner.pk:04d} evt')
        self.assertEqual(account.external_id, 'j1')
        self.assertEqual(lifecycle.open_account_for(self.owner), account)
        with self.assertRaises(lifecycle.LifecycleError):
            self.opened()

    def test_the_host_names_the_account(self):
        with override_settings(FUNDS_ACCOUNT_NAME=f'{__name__}.host_name'):
            account = self.opened()
        self.assertEqual(account.label, 'XX-EUR: custom')

    def test_open_refuses_a_provider_that_cannot_open_accounts(self):
        FakeProvider.capabilities = frozenset({'move'})
        self.addCleanup(setattr, FakeProvider, 'capabilities', frozenset({'create_accounts', 'move'}))
        with self.assertRaises(lifecycle.LifecycleError):
            self.opened()

    def test_funding_writes_both_halves_and_moves_once(self):
        account = self.opened()
        mid = lifecycle.fund_account(account, Decimal('500.00'))
        self.assertEqual(account.balance, Decimal('500.00'))
        self.assertEqual(self.main.balance, Decimal('-500.00'))
        pair = LedgerEntry.objects.filter(movement_id=mid)
        self.assertEqual(sorted(e.direction for e in pair), ['in', 'out'])
        # A retry with the same id is harmless: no second ledger pair, no second bank move.
        lifecycle.fund_account(account, Decimal('500.00'), movement_id=mid)
        self.assertEqual(account.balance, Decimal('500.00'))
        self.assertEqual(len(self.provider.moves), 1)

    def test_a_failed_move_records_nothing(self):
        account = self.opened()
        with mock.patch.object(self.provider, 'move', side_effect=ProviderError('declined')):
            with self.assertRaises(lifecycle.LifecycleError):
                lifecycle.fund_account(account, Decimal('5'))
        self.assertEqual(LedgerEntry.objects.count(), 0)

    def test_a_provider_that_cannot_move_needs_it_done_by_hand(self):
        FundAccount.objects.create(label='M', kind=AccountKind.MAIN, currency='USD', provider='manual')
        jar = FundAccount.objects.create(label='J', kind=AccountKind.EVENT, currency='USD', provider='manual')
        from funds.providers.manual import ManualProvider
        registry.register_provider(ManualProvider())
        with self.assertRaises(lifecycle.LifecycleError):
            lifecycle.fund_account(jar, Decimal('10'))
        lifecycle.fund_account(jar, Decimal('10'), moved_by_hand=True)
        self.assertEqual(jar.balance, Decimal('10.00'))

    def test_amount_must_be_positive_and_same_currency(self):
        account = self.opened()
        with self.assertRaises(lifecycle.LifecycleError):
            lifecycle.fund_account(account, Decimal('0'))
        usd = FundAccount.objects.create(label='U', kind=AccountKind.MAIN, currency='USD', provider='fake')
        with self.assertRaises(lifecycle.LifecycleError):
            lifecycle.move(usd, account, Decimal('1'), description='x')

    def test_close_sweeps_the_rest_back_and_closes(self):
        account = self.opened()
        lifecycle.fund_account(account, Decimal('500.00'))
        entry(account, '120.00', Direction.OUT, status=EntryStatus.PAID)
        swept = lifecycle.close_account(account)
        account.refresh_from_db()
        self.assertEqual(swept, Decimal('380.00'))
        self.assertEqual(account.balance, Decimal('0'))
        self.assertFalse(account.is_active)
        self.assertEqual(self.main.balance, Decimal('-120.00'))
        self.assertIsNone(lifecycle.open_account_for(self.owner))

    def test_close_refuses_while_the_host_has_open_payments(self):
        account = self.opened()
        with override_settings(FUNDS_CLOSE_CHECKS=[f'{__name__}.a_blocker']):
            with self.assertRaisesMessage(lifecycle.LifecycleError, 'approved'):
                lifecycle.close_account(account)
        account.refresh_from_db()
        self.assertTrue(account.is_active)

    def test_close_refuses_with_held_money_or_an_overdrawn_account(self):
        account = self.opened()
        held = entry(account, '10.00', status=EntryStatus.HELD)
        with self.assertRaises(lifecycle.LifecycleError):
            lifecycle.close_account(account)
        entry(account, '30.00', Direction.OUT, status=EntryStatus.PAID)
        # held money is reversed, balance now negative
        entry(account, '10.00', Direction.OUT, status=EntryStatus.REVERSED, reversal_of=held)
        with self.assertRaisesMessage(lifecycle.LifecycleError, 'overdrawn'):
            lifecycle.close_account(account)

    def test_a_closed_event_can_get_a_new_jar(self):
        first = self.opened()
        lifecycle.close_account(first)
        second = self.opened()
        self.assertNotEqual(first.external_id, second.external_id)

    def test_command_runs_the_whole_cycle(self):
        call_command('funds_event', 'open', 'auth.user', self.owner.pk, '--provider', 'fake', '--currency', 'eur')
        call_command('funds_event', 'fund', 'auth.user', self.owner.pk, '--amount', '40')
        call_command('funds_event', 'close', 'auth.user', self.owner.pk)
        self.assertEqual(self.main.balance, Decimal('0'))
        with self.assertRaises(CommandError):
            call_command('funds_event', 'close', 'auth.user', self.owner.pk)

    def test_funds_never_imports_tsp_for_the_close_check(self):
        """The check is configured, not imported: lifecycle names no host."""
        self.assertNotIn('tsp', Path(lifecycle.__file__).read_text().replace('FUNDS_CLOSE_CHECKS', ''))


@override_settings(FUNDS_CLOSE_CHECKS=[f'{__name__}.no_blockers'], FUNDS_ACCOUNT_NAME='')
class LifecycleViewTests(TestCase):
    def setUp(self):
        registry.reset()
        registry.register_provider(FakeProvider())
        registry._loaded = True
        self.addCleanup(registry.reset)
        self.owner = User.objects.create_user('evt', 'e@example.org', 'pw')
        FundAccount.objects.create(label='Main', kind=AccountKind.MAIN, currency='EUR', provider='fake', external_id='main')
        self.finance = make_user('fin', GROUP_FINANCE)
        self.committee = make_user('com', GROUP_TSP)

    def test_only_finance_can_open_fund_or_close(self):
        url = reverse('funds:open_account', args=['auth', 'user', self.owner.pk])
        self.client.force_login(self.committee)
        self.assertEqual(self.client.post(url, {'provider': 'fake', 'currency': 'EUR'}).status_code, 403)
        self.client.force_login(self.finance)
        resp = self.client.post(url, {'provider': 'fake', 'currency': 'EUR'})
        account = lifecycle.open_account_for(self.owner)
        self.assertRedirects(resp, reverse('funds:account', args=[account.pk]))
        self.assertEqual(self.client.post(reverse('funds:fund', args=[account.pk]), {'amount': '25'}).status_code, 302)
        self.assertEqual(account.balance, Decimal('25.00'))
        self.client.post(reverse('funds:close', args=[account.pk]))
        account.refresh_from_db()
        self.assertFalse(account.is_active)

    def test_actions_need_post(self):
        self.client.force_login(self.finance)
        self.assertEqual(self.client.get(reverse('funds:close', args=[1])).status_code, 405)

    def test_bad_amount_is_reported_not_crashed(self):
        self.client.force_login(self.finance)
        account = FundAccount.objects.create(label='J', kind=AccountKind.EVENT, currency='EUR', provider='fake', external_id='j')
        for amount in ('abc', '12,50', 'nan'):
            resp = self.client.post(reverse('funds:fund', args=[account.pk]), {'amount': amount}, follow=True)
            self.assertContains(resp, 'Enter the amount as a number')

    def test_buttons_show_to_finance_only(self):
        account = FundAccount.objects.create(label='J', kind=AccountKind.EVENT, currency='EUR', provider='fake', external_id='j')
        self.client.force_login(self.finance)
        self.assertContains(self.client.get(reverse('funds:account', args=[account.pk])), 'Close and sweep back')
        self.client.force_login(self.committee)
        self.assertNotContains(self.client.get(reverse('funds:account', args=[account.pk])), 'Close and sweep back')


class LiveEventNameTests(TestCase):
    def test_screens_show_the_event_as_it_is_called_now(self):
        owner = User.objects.create_user('oldname', 'o@example.org', 'pw')
        account = FundAccount.objects.create(
            label='XX-EUR: oldname', kind=AccountKind.EVENT, currency='EUR',
            owner_type=ContentType.objects.get_for_model(owner), owner_id=owner.pk)
        owner.username = 'newname'
        owner.save()
        self.client.force_login(make_user('fin', GROUP_FINANCE))
        for url in (reverse('funds:account', args=[account.pk]), reverse('funds:overview')):
            page = self.client.get(url)
            self.assertContains(page, 'XX-EUR: oldname')
            self.assertContains(page, 'newname')


class SetupWarningTests(TestCase):
    """Finance is told, on the Funding pages, when event money cannot be funded for want of a main account."""

    def setUp(self):
        from funds import registry
        from funds.tests import FakeProvider
        registry.reset()
        registry.register_provider(FakeProvider())
        registry._loaded = True
        self.addCleanup(registry.reset)
        self.finance = make_user('fin', GROUP_FINANCE)
        self.committee = make_user('com', GROUP_TSP)

    def warned(self, user, name='funds:overview', args=()):
        self.client.force_login(user)
        return "marvinToast('warning'" in self.client.get(reverse(name, args=args)).content.decode()

    def test_finance_is_warned_when_no_main_account_exists_at_all(self):
        self.assertTrue(self.warned(self.finance))

    def test_the_committee_is_not_warned(self):
        self.assertFalse(self.warned(self.committee))

    def test_no_warning_once_a_main_account_exists(self):
        FundAccount.objects.create(label='Main', kind=AccountKind.MAIN, currency='EUR', provider='fake', external_id='m')
        self.assertFalse(self.warned(self.finance))

    def test_an_event_account_in_a_currency_with_no_main_account_is_named(self):
        from funds import services
        FundAccount.objects.create(label='Main', kind=AccountKind.MAIN, currency='EUR', provider='fake', external_id='m')
        FundAccount.objects.create(label='Jar', kind=AccountKind.EVENT, currency='USD', provider='fake', external_id='j')
        gaps = services.main_account_gaps()
        self.assertEqual(len(gaps), 1)
        self.assertIn('main USD account', gaps[0])

    def test_a_provider_that_cannot_move_money_never_needs_one(self):
        from funds import registry, services
        from funds.providers.manual import ManualProvider
        registry.reset()
        registry.register_provider(ManualProvider())
        registry._loaded = True
        self.assertEqual(services.main_account_gaps(), [])

    def test_the_event_account_page_warns_too(self):
        account = FundAccount.objects.create(label='Jar', kind=AccountKind.EVENT, currency='EUR', provider='fake', external_id='j')
        self.assertTrue(self.warned(self.finance, 'funds:account', (account.pk,)))


class MainAccountSetupTests(TestCase):
    def setUp(self):
        from funds import registry
        registry.reset()
        self.bank = FakeProvider()
        registry.register_provider(self.bank)
        registry._loaded = True
        self.addCleanup(registry.reset)
        self.finance = make_user('fin', GROUP_FINANCE)
        self.committee = make_user('com', GROUP_TSP)

    def test_only_the_providers_main_balances_are_offered_and_not_jars(self):
        self.assertEqual([c.external_id for c in lifecycle.main_candidates('fake')], ['s-eur', 's-usd'])

    def test_choosing_one_records_it_with_the_providers_currency_and_clears_the_warning(self):
        from funds import services
        self.assertTrue(services.main_account_gaps())
        account = lifecycle.set_main_account('fake', 's-eur')
        self.assertEqual((account.kind, account.currency, account.label), (AccountKind.MAIN, 'EUR', 'Main EUR'))
        self.assertEqual(services.main_account_gaps(), [])
        self.assertEqual([c.external_id for c in lifecycle.main_candidates('fake')], ['s-usd'])
        self.assertEqual(lifecycle.set_main_account('fake', 's-eur'), account)   # repeating is harmless
        self.assertEqual(FundAccount.objects.filter(kind=AccountKind.MAIN).count(), 1)

    def test_a_jar_or_unknown_id_or_second_main_in_a_currency_is_refused(self):
        for bad in ('jar-1', 'nope'):
            with self.assertRaises(lifecycle.LifecycleError):
                lifecycle.set_main_account('fake', bad)
        lifecycle.set_main_account('fake', 's-eur')
        self.bank.listed.append(ProviderAccount('s-eur-2', 'EUR 2', 'EUR', Decimal('1'), standard=True))
        with self.assertRaises(lifecycle.LifecycleError):
            lifecycle.set_main_account('fake', 's-eur-2')

    def test_an_existing_account_cannot_be_turned_into_a_main_account(self):
        FundAccount.objects.create(label='J', kind=AccountKind.EVENT, currency='EUR', provider='fake', external_id='s-eur')
        with self.assertRaises(lifecycle.LifecycleError):
            lifecycle.set_main_account('fake', 's-eur')

    def test_a_provider_that_cannot_list_is_reported_not_crashed(self):
        with mock.patch.object(self.bank, 'list_accounts', side_effect=ProviderError('down')):
            with self.assertRaises(lifecycle.LifecycleError):
                lifecycle.main_candidates('fake')
            self.client.force_login(self.finance)
            self.assertContains(self.client.get(reverse('funds:main_accounts')), 'could not list its balances')

    def test_the_page_and_button_are_for_finance(self):
        self.client.force_login(self.finance)
        page = self.client.get(reverse('funds:main_accounts'))
        self.assertContains(page, 'Use as main EUR account')
        self.assertContains(page, 'Main accounts</a>')
        resp = self.client.post(reverse('funds:set_main'), {'provider': 'fake', 'external_id': 's-eur'})
        self.assertRedirects(resp, reverse('funds:main_accounts'))
        self.assertTrue(FundAccount.objects.filter(kind=AccountKind.MAIN, external_id='s-eur').exists())
        self.client.force_login(self.committee)
        self.assertEqual(self.client.post(reverse('funds:set_main'), {'provider': 'fake', 'external_id': 's-usd'}).status_code, 403)
        page = self.client.get(reverse('funds:main_accounts'))
        self.assertNotContains(page, 'Use as main')
        self.assertEqual(page.status_code, 200)

    def test_the_command_lists_and_sets(self):
        from io import StringIO
        out = StringIO()
        call_command('funds_main', 'fake', stdout=out)
        self.assertIn('s-eur', out.getvalue())
        call_command('funds_main', 'fake', '--use', 's-eur', stdout=out)
        self.assertTrue(FundAccount.objects.filter(kind=AccountKind.MAIN).exists())
        with self.assertRaises(CommandError):
            call_command('funds_main', 'fake', '--use', 'jar-1')


class ListingProvider(FakeProvider):
    """A provider that can be asked what it already holds, as Wise can."""
    capabilities = frozenset({'create_accounts', 'move', 'list_accounts'})

    def __init__(self):
        super().__init__()
        self.fail_listing = False

    def list_accounts(self):
        if self.fail_listing:
            raise ProviderError('down')
        return self.listed + list(self.created.values())


@override_settings(FUNDS_CLOSE_CHECKS=[f'{__name__}.no_blockers'], FUNDS_ACCOUNT_NAME=f'{__name__}.host_name')
class NoDuplicateJarTests(TestCase):
    """A provider may hold two accounts of one name, so the name is checked first and an existing jar used."""

    def setUp(self):
        registry.reset()
        self.provider = ListingProvider()
        registry.register_provider(self.provider)
        registry._loaded = True
        self.addCleanup(registry.reset)
        self.owner = User.objects.create_user('evt', 'e@example.org', 'pw')
        self.provider.listed.append(ProviderAccount('there', 'XX-EUR: custom', 'EUR', Decimal('0')))

    def open(self, owner=None):
        return lifecycle.open_account(owner or self.owner, provider_id='fake', currency='EUR')

    def test_a_jar_of_that_name_at_the_provider_is_used_not_duplicated(self):
        account = self.open()
        self.assertEqual(account.external_id, 'there')
        self.assertTrue(account.reused)
        self.assertEqual(self.provider.created, {})
        self.assertEqual(FundAccount.objects.filter(external_id='there').count(), 1)

    def test_a_jar_of_that_name_that_already_holds_money_is_refused(self):
        self.provider.listed[-1] = ProviderAccount('there', 'XX-EUR: custom', 'EUR', Decimal('10000'))
        with self.assertRaisesMessage(lifecycle.LifecycleError, 'holds 10000 EUR'):
            self.open()
        self.assertEqual(FundAccount.objects.count(), 0)

    def test_the_name_is_compared_ignoring_case_and_spacing(self):
        self.provider.listed[-1] = ProviderAccount('there', ' xx-eur:  CUSTOM ', 'EUR', Decimal('0'))
        self.assertEqual(self.open().external_id, 'there')

    def test_a_jar_in_another_currency_or_the_main_balance_does_not_count(self):
        self.provider.listed[-1] = ProviderAccount('there', 'XX-EUR: custom', 'USD', Decimal('0'))
        self.provider.listed.append(ProviderAccount('main', 'XX-EUR: custom', 'EUR', Decimal('9'), standard=True))
        account = self.open()
        self.assertFalse(account.reused)
        self.assertEqual(len(self.provider.created), 1)

    def test_no_match_opens_a_new_jar(self):
        self.provider.listed.pop()
        account = self.open()
        self.assertFalse(account.reused)
        self.assertEqual(account.external_id, 'j1')

    def test_two_at_the_provider_is_refused_with_their_ids(self):
        self.provider.listed.append(ProviderAccount('there2', 'XX-EUR: custom', 'EUR', Decimal('0')))
        with self.assertRaisesMessage(lifecycle.LifecycleError, 'there, there2'):
            self.open()
        self.assertEqual(FundAccount.objects.count(), 0)

    def test_it_is_refused_when_the_jar_already_belongs_to_another_event(self):
        other = User.objects.create_user('other', 'o@example.org', 'pw')
        self.open(other)
        with self.assertRaisesMessage(lifecycle.LifecycleError, 'already used for'):
            self.open()

    def test_a_closed_jar_of_the_same_event_is_reopened_not_duplicated(self):
        first = self.open()
        FundAccount.objects.filter(pk=first.pk).update(is_active=False)
        again = self.open()
        self.assertEqual(again.pk, first.pk)
        self.assertTrue(FundAccount.objects.get(pk=first.pk).is_active)

    def test_a_closed_jar_of_a_different_event_is_not_taken_over(self):
        other = User.objects.create_user('other', 'o@example.org', 'pw')
        FundAccount.objects.filter(pk=self.open(other).pk).update(is_active=False)
        with self.assertRaisesMessage(lifecycle.LifecycleError, 'already used for'):
            self.open()

    def test_if_the_provider_cannot_be_checked_nothing_is_opened(self):
        self.provider.fail_listing = True
        with self.assertRaisesMessage(lifecycle.LifecycleError, 'Nothing was opened'):
            self.open()
        self.assertEqual((FundAccount.objects.count(), self.provider.created), (0, {}))

    def test_a_provider_that_cannot_list_is_not_checked(self):
        registry.reset()
        registry.register_provider(FakeProvider())
        registry._loaded = True
        self.assertFalse(self.open().reused)
