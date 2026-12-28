"""The inbound pool (T7): assigning, opening accounts only when needed, quarantine and the queue."""

from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from funds import pool, registry
from funds.base import FundsProvider, ProviderAccount, ProviderError
from funds.models import AccountKind, EntryStatus, FundAccount, InboundAssignment, PoolWaiting
from funds.tests import entry, make_user
from profile.groups import GROUP_FINANCE, GROUP_TSP


class Bank(FundsProvider):
    provider_id = 'fake'
    label = 'Fake bank'
    capabilities = frozenset({'create_accounts', 'receive_payments', 'move'})

    def __init__(self):
        self.created, self.details, self.fail = {}, 'IBAN: XX00 TEST', None

    def get_account(self, external_id):
        return ProviderAccount(external_id, '', 'EUR', Decimal('0'))

    def create_account(self, label, currency, *, receives_payments=False, idempotency_key=''):
        if self.fail:
            raise ProviderError(self.fail)
        acct = self.created.setdefault(idempotency_key, ProviderAccount(
            f'p{len(self.created) + 1}', label, currency, Decimal('0'),
            receiving_details=self.details if receives_payments else ''))
        return acct

    def move(self, *a, **k):
        return 'm'


@override_settings(FUNDS_INBOUND_ENABLED=True, FUNDS_POOL_SLOTS=3, FUNDS_WINDOW_DAYS=45,
                   FUNDS_CLOSE_CHECKS=[], FUNDS_ACCOUNT_NAME='')
class PoolTests(TestCase):
    def setUp(self):
        registry.reset()
        self.bank = Bank()
        registry.register_provider(self.bank)
        registry._loaded = True
        self.addCleanup(registry.reset)
        self.ct = ContentType.objects.get_for_model(User)
        self.now = timezone.now()

    def event(self, name):
        owner = User.objects.create_user(name, f'{name}@example.org', 'pw')
        FundAccount.objects.create(label=name, kind=AccountKind.EVENT, currency='EUR', provider='fake',
                                   external_id=f'j-{name}', owner_type=self.ct, owner_id=owner.pk)
        return owner

    def assign(self, owner, days=(0, 10), currency='EUR'):
        return pool.assign(owner, currency, valid_from=self.now + timedelta(days=days[0]),
                           valid_until=self.now + timedelta(days=days[1]))

    def test_the_first_event_opens_a_slot_with_payment_details(self):
        a = self.assign(self.event('a'))
        self.assertEqual(a.account.kind, AccountKind.POOL)
        self.assertEqual(a.account.receiving_details, 'IBAN: XX00 TEST')
        self.assertEqual(a.quarantine_until, a.valid_until + timedelta(days=45))
        self.assertEqual(FundAccount.objects.filter(kind=AccountKind.POOL).count(), 1)

    def test_a_second_event_in_a_different_period_reuses_the_slot_after_quarantine(self):
        first = self.assign(self.event('a'), days=(0, 10))
        later = self.assign(self.event('b'), days=(56, 70))      # after the 45 days
        self.assertEqual(first.account, later.account)
        self.assertEqual(FundAccount.objects.filter(kind=AccountKind.POOL).count(), 1)

    def test_quarantine_counts_as_taken_so_an_overlapping_event_gets_its_own_slot(self):
        first = self.assign(self.event('a'), days=(0, 10))
        near = self.assign(self.event('b'), days=(20, 30))       # inside a's quarantine
        self.assertNotEqual(first.account, near.account)
        overlap = self.assign(self.event('c'), days=(5, 15))     # overlaps a outright
        self.assertNotEqual(overlap.account, first.account)

    def test_a_slot_holding_money_is_not_reused(self):
        first = self.assign(self.event('a'), days=(-60, -50))   # quarantine over
        entry(first.account, '5.00', status=EntryStatus.MATCHED)
        again = self.assign(self.event('b'), days=(0, 10))
        self.assertNotEqual(first.account, again.account)
        self.assertEqual(pool.slot_state(first.account, self.now)[0], 'holding')

    def test_when_all_slots_are_taken_the_request_waits_and_alerts(self):
        for name in 'abc':
            self.assign(self.event(name))
        with mock.patch('profile.services.push_notifications.send_push_to_group') as push:
            result = self.assign(self.event('d'))
        self.assertIsInstance(result, PoolWaiting)
        self.assertEqual(push.call_count, 2)
        self.assertEqual(FundAccount.objects.filter(kind=AccountKind.POOL).count(), 3)   # never past the cap

    def test_the_queue_is_served_oldest_first_when_a_slot_frees_up(self):
        for name in 'abc':
            self.assign(self.event(name), days=(-60, -50))      # all three long finished
        # They are free again, so a new request is simply served; make them busy first.
        InboundAssignment.objects.all().delete()
        for name in ('x', 'y', 'z'):
            self.assign(self.event(name), days=(0, 10))
        with mock.patch('profile.services.push_notifications.send_push_to_group'):
            waiting = self.assign(self.event('late'), days=(20, 30))
        self.assertIsInstance(waiting, PoolWaiting)
        self.assertEqual(pool.process_waiting(), [])           # still nothing free
        InboundAssignment.objects.update(valid_from=self.now - timedelta(days=100),
                                         valid_until=self.now - timedelta(days=90),
                                         quarantine_until=self.now - timedelta(days=45))
        served = pool.process_waiting()
        self.assertEqual([a.owner_label for a in served], ['late'])
        self.assertFalse(PoolWaiting.objects.exists())

    def test_asking_again_returns_what_the_event_already_has(self):
        owner = self.event('a')
        first = self.assign(owner)
        self.assertEqual(self.assign(owner), first)
        self.assertEqual(InboundAssignment.objects.count(), 1)

    def test_only_usd_gbp_and_eur_and_only_when_switched_on(self):
        owner = self.event('a')
        with self.assertRaisesMessage(pool.PoolError, 'EUR, GBP, USD only'):
            self.assign(owner, currency='CHF')
        with override_settings(FUNDS_INBOUND_ENABLED=False):
            with self.assertRaisesMessage(pool.PoolError, 'switched off'):
                self.assign(owner)

    def test_the_event_must_have_an_open_account_and_a_sensible_period(self):
        bare = User.objects.create_user('bare', 'b@example.org', 'pw')
        with self.assertRaisesMessage(pool.PoolError, 'no open account'):
            self.assign(bare)
        with self.assertRaisesMessage(pool.PoolError, 'end after'):
            self.assign(self.event('a'), days=(5, 5))

    def test_an_account_without_payment_details_is_refused_and_nothing_is_recorded(self):
        self.bank.details = ''
        with self.assertRaisesMessage(pool.PoolError, 'no payment details'):
            self.assign(self.event('a'))
        self.assertFalse(FundAccount.objects.filter(kind=AccountKind.POOL).exists())

    def test_a_provider_refusal_is_reported_and_leaves_nothing_behind(self):
        self.bank.fail = 'not enabled'
        with self.assertRaisesMessage(pool.PoolError, 'not enabled'):
            self.assign(self.event('a'))
        self.assertFalse(InboundAssignment.objects.exists())
        self.bank.fail = None
        self.assertEqual(self.assign(self.event('b')).account.label, 'Pool EUR 01')

    def test_assignment_history_is_kept_not_overwritten(self):
        self.assign(self.event('a'), days=(0, 10))
        self.assign(self.event('b'), days=(60, 70))
        self.assertEqual(InboundAssignment.objects.count(), 2)

    def test_the_command_assigns_and_reports(self):
        owner = self.event('cmd')
        call_command('funds_pool', 'assign', 'auth.user', owner.pk, '--currency', 'eur', '--until',
                     (self.now + timedelta(days=30)).date().isoformat())
        self.assertEqual(InboundAssignment.objects.get().owner_label, 'cmd')
        with self.assertRaises(CommandError):
            call_command('funds_pool', 'assign', 'auth.user', owner.pk, '--currency', 'CHF', '--until', '2030-01-01')
        call_command('funds_pool', 'process')

    def test_the_event_page_shows_where_donors_pay_and_the_pool_page_the_queue(self):
        owner = self.event('shown')
        self.assign(owner)
        self.client.force_login(make_user('fin', GROUP_FINANCE))
        account = FundAccount.objects.get(kind=AccountKind.EVENT, owner_id=owner.pk)
        page = self.client.get(reverse('funds:account', args=[account.pk]))
        self.assertContains(page, 'Where donors pay')
        self.assertContains(page, 'IBAN: XX00 TEST')
        self.assertContains(page, f'EVT{owner.pk:04d}-')
        self.assertEqual(self.client.get(reverse('funds:pool')).status_code, 200)


def candidate_events():
    from datetime import date
    return [{'owner': User.objects.get(username='gala'), 'end': date(2030, 6, 30), 'currency': 'EUR'},
            {'owner': User.objects.get(username='noacct'), 'end': date(2030, 6, 30), 'currency': 'EUR'}]


@override_settings(FUNDS_INBOUND_ENABLED=True, FUNDS_POOL_SLOTS=2, FUNDS_CLOSE_CHECKS=[], FUNDS_ACCOUNT_NAME='',
                   FUNDS_INBOUND_EVENTS=f'{__name__}.candidate_events')
class PoolFormTests(TestCase):
    def setUp(self):
        registry.reset()
        registry.register_provider(Bank())
        registry._loaded = True
        self.addCleanup(registry.reset)
        self.ct = ContentType.objects.get_for_model(User)
        self.gala = User.objects.create_user('gala', 'g@example.org', 'pw')
        User.objects.create_user('noacct', 'n@example.org', 'pw')
        FundAccount.objects.create(label='Gala', kind=AccountKind.EVENT, currency='EUR', provider='fake',
                                   external_id='jg', owner_type=self.ct, owner_id=self.gala.pk)
        self.finance = make_user('fin', GROUP_FINANCE)
        self.key = f'auth.user:{self.gala.pk}'
        self.url = reverse('funds:pool_create')

    def post(self, **over):
        data = {'event': self.key, 'currency': 'EUR', 'end': '2030-06-30', 'start': '2030-06-01', **over}
        return self.client.post(self.url, data, follow=True)

    def test_the_form_lists_only_events_with_an_open_account_and_prefills_their_dates(self):
        self.client.force_login(self.finance)
        page = self.client.get(self.url)
        self.assertContains(page, 'gala')
        self.assertNotContains(page, 'noacct')
        self.assertContains(page, 'data-end="2030-06-30"')

    def test_creating_a_pool_assigns_an_account_for_the_chosen_dates(self):
        self.client.force_login(self.finance)
        page = self.post()
        a = InboundAssignment.objects.get()
        self.assertEqual((a.owner_id, a.account.currency, a.account.kind), (self.gala.pk, 'EUR', AccountKind.POOL))
        self.assertEqual(a.valid_until.date().isoformat(), '2030-06-30')
        self.assertEqual(a.valid_from.date().isoformat(), '2030-06-01')
        self.assertContains(page, 'now has Pool EUR 01')

    def test_an_event_not_offered_cannot_be_chosen_by_hand(self):
        self.client.force_login(self.finance)
        other = User.objects.get(username='noacct')
        page = self.post(event=f'auth.user:{other.pk}')
        self.assertContains(page, 'Choose an event from the list')
        self.assertFalse(InboundAssignment.objects.exists())

    def test_bad_input_is_reported_and_creates_nothing(self):
        self.client.force_login(self.finance)
        for over, text in (({'currency': 'CHF'}, 'Choose one of'), ({'end': 'soon'}, 'year-month-day'),
                           ({'end': '2030-05-01'}, 'end after')):
            with self.subTest(over=over):
                self.assertContains(self.post(**over), text)
        self.assertFalse(InboundAssignment.objects.exists())

    def test_switched_off_the_form_says_so_and_refuses(self):
        self.client.force_login(self.finance)
        with override_settings(FUNDS_INBOUND_ENABLED=False):
            self.assertContains(self.client.get(self.url), 'switched off')
            self.assertContains(self.post(), 'switched off')
        self.assertFalse(InboundAssignment.objects.exists())

    def test_the_pool_tab_then_lists_it(self):
        self.client.force_login(self.finance)
        self.post()
        page = self.client.get(reverse('funds:pool'))
        self.assertEqual([s['currency'] for s in page.context['sections']], ['EUR'])


class ListingBank(Bank):
    capabilities = frozenset({'create_accounts', 'receive_payments', 'move', 'list_accounts'})

    def __init__(self):
        super().__init__()
        self.listed, self.fetch_fails = [], False

    def list_accounts(self):
        return self.listed + list(self.created.values())

    def receiving_details_for(self, external_id, currency):
        if self.fetch_fails:
            raise ProviderError('not enabled')
        return f'IBAN: EXISTING {external_id}'


@override_settings(FUNDS_INBOUND_ENABLED=True, FUNDS_POOL_SLOTS=3, FUNDS_WINDOW_DAYS=45,
                   FUNDS_CLOSE_CHECKS=[], FUNDS_ACCOUNT_NAME='')
class ExistingPoolJarTests(TestCase):
    """A pool slot whose name the provider already holds is adopted, not opened a second time."""

    def setUp(self):
        registry.reset()
        self.bank = ListingBank()
        self.bank.listed.append(ProviderAccount('old', 'Pool EUR 01', 'EUR', Decimal('0')))
        registry.register_provider(self.bank)
        registry._loaded = True
        self.addCleanup(registry.reset)

    def open(self):
        return pool._open_slot('EUR', 'fake')

    def test_the_existing_jar_is_recorded_with_its_fetched_payment_details(self):
        slot = self.open()
        self.assertEqual((slot.external_id, slot.kind, slot.receiving_details),
                         ('old', AccountKind.POOL, 'IBAN: EXISTING old'))
        self.assertEqual(self.bank.created, {})

    def test_without_details_it_is_refused_and_nothing_is_recorded(self):
        self.bank.fetch_fails = True
        with self.assertRaisesMessage(pool.PoolError, 'Nothing was opened'):
            self.open()
        self.assertEqual(FundAccount.objects.count(), 0)
        self.assertEqual(self.bank.created, {})

    def test_a_jar_already_recorded_here_is_not_taken_twice(self):
        FundAccount.objects.create(label='x', kind=AccountKind.EVENT, currency='EUR', provider='fake', external_id='old')
        with self.assertRaisesMessage(pool.PoolError, 'already recorded'):
            self.open()

    def test_no_match_opens_a_new_jar_as_before(self):
        self.bank.listed.clear()
        self.assertEqual(self.open().external_id, 'p1')


class DetailsBank(ListingBank):
    """A bank that says which accounts already have payment details, and can rename them."""

    def __init__(self):
        super().__init__()
        self.issued, self.names, self.refuses = {}, {}, False

    def issued_details(self):
        return self.issued

    def rename_account(self, external_id, label):
        if self.refuses:
            raise ProviderError('no')
        self.names[external_id] = label


@override_settings(FUNDS_INBOUND_ENABLED=True, FUNDS_POOL_SLOTS=2, FUNDS_WINDOW_DAYS=45, FUNDS_CLOSE_CHECKS=[])
class AddAccountTests(TestCase):
    """An account that has payment details is never thrown away: after its event it serves another one."""

    def setUp(self):
        registry.reset()
        self.bank = DetailsBank()
        registry.register_provider(self.bank)
        registry._loaded = True
        self.addCleanup(registry.reset)
        self.ended, self.running = self.event('ended', is_active=False), self.event('running')
        for id_, currency, extra in (('main', 'EUR', {'standard': True}), ('j-ended', 'EUR', {}), ('j-running', 'EUR', {}),
                                     ('spare', 'GBP', {}), ('francs', 'CHF', {}), ('invested', 'EUR', {'usable': False})):
            self.bank.listed.append(ProviderAccount(id_, f'Name of {id_}', currency, Decimal('0'), **extra))
            self.bank.issued[id_] = f'IBAN: {id_}'
        self.bank.listed.append(ProviderAccount('plain', 'Pool EUR 01', 'EUR', Decimal('0')))   # has no details
        self.url = reverse('funds:pool_add')

    def event(self, name, is_active=True):
        owner = User.objects.create_user(name, f'{name}@example.org', 'pw')
        return FundAccount.objects.create(
            label=name, kind=AccountKind.EVENT, currency='EUR', provider='fake', external_id=f'j-{name}',
            owner_type=ContentType.objects.get_for_model(User), owner_id=owner.pk, is_active=is_active)

    def test_only_free_accounts_with_details_are_offered(self):
        self.assertEqual([c['account'].external_id for c in pool.reusable()], ['j-ended', 'spare'])

    def test_a_finished_events_account_rests_and_then_serves_the_next_event(self):
        entry(self.ended, '20.00')
        slot, renamed = pool.add('j-ended')
        # The name skips one the bank already uses for another account.
        self.assertEqual((slot.label, slot.kind, slot.receiving_details), ('Pool EUR 02', AccountKind.POOL, 'IBAN: j-ended'))
        self.assertTrue(renamed)
        self.assertEqual(self.bank.names, {'j-ended': 'Pool EUR 02'})
        # The event keeps its own row and ledger, and the new pool account starts empty.
        self.ended.refresh_from_db()
        self.assertEqual((self.ended.external_id, self.ended.balance, slot.balance), ('', Decimal('20.00'), Decimal('0')))
        now = timezone.now()
        self.assertEqual(pool.slot_state(slot, now)[0], 'quarantine')
        self.assertFalse(pool._available(slot, now, now + timedelta(days=30)))
        later = pool.assign(self.running.owner, 'EUR', valid_from=now + timedelta(days=46), valid_until=now + timedelta(days=60))
        self.assertEqual(later.account, slot)
        self.assertNotIn('j-ended', [c['account'].external_id for c in pool.reusable()])

    def test_an_account_no_event_used_is_free_at_once(self):
        slot, _ = pool.add('spare')
        self.assertEqual(pool.slot_state(slot, timezone.now())[0], 'free')

    def test_what_is_not_offered_cannot_be_added(self):
        for id_ in ('main', 'j-running', 'plain', 'francs', 'invested', 'nonsense', ''):
            with self.subTest(id_), self.assertRaisesMessage(pool.PoolError, 'in use, or it has no payment details'):
                pool.add(id_)
        self.bank.listed[1] = ProviderAccount('j-ended', 'x', 'EUR', Decimal('12.50'))
        with self.assertRaisesMessage(pool.PoolError, 'still holds 12.50 EUR'):
            pool.add('j-ended')
        for n in range(2):
            FundAccount.objects.create(label=f'Pool GBP 0{n + 1}', kind=AccountKind.POOL, currency='GBP', provider='fake')
        with self.assertRaisesMessage(pool.PoolError, 'already has 2 GBP accounts'):
            pool.add('spare')
        self.assertFalse(self.bank.names)

    def test_finance_adds_one_on_the_page_and_is_told_when_the_bank_keeps_the_old_name(self):
        self.client.force_login(make_user('fin', GROUP_FINANCE))
        page = self.client.get(self.url)
        self.assertContains(page, 'Name of j-ended')
        self.assertContains(page, 'It will be called Pool EUR 02')
        self.bank.refuses = True
        page = self.client.post(self.url, {'external_id': 'j-ended'}, follow=True)
        self.assertContains(page, 'Pool EUR 02 is in the funding pools now')
        self.assertContains(page, 'Rename the account to &quot;Pool EUR 02&quot; there')
        self.assertContains(self.client.post(self.url, {'external_id': 'j-ended'}, follow=True), 'That account is in use')

    def test_a_bank_that_does_not_answer_is_reported(self):
        self.client.force_login(make_user('fin', GROUP_FINANCE))
        with mock.patch.object(self.bank, 'list_accounts', side_effect=ProviderError('down')):
            self.assertContains(self.client.get(self.url), 'could not list its accounts and their details: down')

    def test_the_committee_cannot_use_it(self):
        self.client.force_login(make_user('com', GROUP_TSP))
        for response in (self.client.get(self.url), self.client.post(self.url, {'external_id': 'spare'})):
            self.assertEqual(response.status_code, 403)
        self.assertFalse(FundAccount.objects.filter(kind=AccountKind.POOL).exists())
