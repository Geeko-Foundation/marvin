"""The set-up wizard: main account, the event's account, funding. Progress is read from real state."""

from datetime import date
from decimal import Decimal

from django.contrib.auth.models import User
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase, override_settings
from django.urls import reverse

from funds import lifecycle, registry, setup
from funds.base import ProviderAccount
from funds.models import AccountKind, Direction, FundAccount, LedgerEntry
from funds.tests import FakeProvider, make_user
from profile.groups import GROUP_FINANCE, GROUP_TSP


def events():
    return [{'owner': User.objects.get(username='gala'), 'currency': 'EUR', 'end': date(2030, 6, 30),
             'budget': Decimal('5000.00')}]


@override_settings(FUNDS_EVENTS=f'{__name__}.events', FUNDS_CLOSE_CHECKS=[], FUNDS_ACCOUNT_NAME='')
class SetupWizardTests(TestCase):
    def setUp(self):
        registry.reset()
        self.bank = FakeProvider()
        registry.register_provider(self.bank)
        registry._loaded = True
        self.addCleanup(registry.reset)
        self.gala = User.objects.create_user('gala', 'g@example.org', 'pw')
        self.finance = make_user('fin', GROUP_FINANCE)
        self.client.force_login(self.finance)
        self.url = reverse('funds:setup', args=['auth', 'user', self.gala.pk])

    def post(self, **data):
        return self.client.post(self.url, data, follow=True)

    def test_a_new_event_starts_at_the_main_account_step(self):
        page = self.client.get(self.url)
        self.assertEqual(page.context['current'], 'main')
        self.assertContains(page, 'Use as main EUR account')
        self.assertNotContains(page, 'Use as main USD account')    # only this event's currency

    def test_the_whole_path_in_order_and_each_step_acts_for_real(self):
        self.post(action='main', external_id='s-eur')
        self.assertTrue(FundAccount.objects.filter(kind=AccountKind.MAIN, currency='EUR').exists())
        self.assertEqual(self.client.get(self.url).context['current'], 'account')
        page = self.post(action='account')
        account = lifecycle.open_account_for(self.gala)
        self.assertEqual(page.context['current'], 'fund')
        self.post(action='fund', amount='250.00')
        self.assertEqual(account.balance, Decimal('250.00'))
        page = self.client.get(self.url)
        self.assertTrue(page.context['complete'])
        self.assertContains(page, 'All set')
        self.assertContains(page, f'EVT{self.gala.pk:04d}-')
        self.assertContains(page, 'Create an inbound funding pool')

    def test_funding_can_be_skipped_and_is_empty_by_default(self):
        self.post(action='main', external_id='s-eur')
        self.post(action='account')
        page = self.client.get(self.url)
        self.assertNotContains(page, 'name="amount" value=')      # the amount is left for finance to enter
        self.assertEqual(page.context['current'], 'fund')
        skipped = self.client.get(self.url + '?done=1')
        self.assertTrue(skipped.context['complete'])

    def test_progress_comes_from_real_data_so_a_return_visit_resumes(self):
        FundAccount.objects.create(label='Main EUR', kind=AccountKind.MAIN, currency='EUR', provider='fake', external_id='m')
        state = setup.progress(self.gala, 'EUR', 'fake')
        self.assertEqual((state['current'], [s['state'] for s in state['steps']]), ('account', ['done', 'current', 'todo']))
        lifecycle.open_account(self.gala, provider_id='fake', currency='EUR')
        self.assertEqual(setup.progress(self.gala, 'EUR', 'fake')['current'], 'fund')

    def test_a_main_balance_in_another_currency_is_refused(self):
        page = self.post(action='main', external_id='s-usd')
        self.assertContains(page, 'This event is in EUR, but that is a USD balance')
        self.assertFalse(FundAccount.objects.filter(kind=AccountKind.MAIN).exists())

    def test_steps_cannot_be_done_out_of_order(self):
        self.assertContains(self.post(action='fund', amount='5'), 'Open the event account first')
        self.assertContains(self.post(action='account'), 'Set up the EUR main account first')
        self.assertIsNone(lifecycle.open_account_for(self.gala))
        self.assertFalse(LedgerEntry.objects.exists())

    def test_a_refusal_is_reported_on_the_same_step(self):
        self.post(action='main', external_id='s-eur')
        self.post(action='account')
        self.assertContains(self.post(action='fund', amount='abc'), 'Enter the amount as a number')

    def test_only_finance_and_only_offered_events(self):
        self.client.force_login(make_user('com', GROUP_TSP))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.url, {'action': 'account'}).status_code, 403)
        self.client.force_login(self.finance)
        other = User.objects.create_user('other', 'o@example.org', 'pw')
        self.assertEqual(self.client.get(reverse('funds:setup', args=['auth', 'user', other.pk])).status_code, 404)

    def test_the_picker_lists_events_with_their_state(self):
        page = self.client.get(reverse('funds:setup_pick'))
        self.assertContains(page, 'gala')
        self.assertContains(page, 'Not set up')
        FundAccount.objects.create(label='Main EUR', kind=AccountKind.MAIN, currency='EUR', provider='fake', external_id='m')
        lifecycle.open_account(self.gala, provider_id='fake', currency='EUR')
        self.assertContains(self.client.get(reverse('funds:setup_pick')), 'Account open')

    def test_entry_points_lead_here(self):
        self.assertContains(self.client.get(reverse('funds:overview')), reverse('funds:setup_pick'))
        gala_page = self.client.get(reverse('funds:owner', args=['auth', 'user', self.gala.pk]))
        self.assertContains(gala_page, self.url)

    def test_the_pool_form_is_preselected_from_the_summary_link(self):
        with override_settings(FUNDS_INBOUND_EVENTS=f'{__name__}.inbound'):
            FundAccount.objects.create(label='Main EUR', kind=AccountKind.MAIN, currency='EUR', provider='fake', external_id='m')
            lifecycle.open_account(self.gala, provider_id='fake', currency='EUR')
            page = self.client.get(reverse('funds:pool_create') + f'?event=auth.user:{self.gala.pk}')
            self.assertContains(page, f'value="auth.user:{self.gala.pk}" data-end="2030-06-30" data-currency="EUR" selected')


def inbound():
    return events()
