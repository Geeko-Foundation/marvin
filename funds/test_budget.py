"""An event account against its budget: warn on funding past it, show it, return the excess."""

from decimal import Decimal

from django.contrib.auth.models import User
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase, override_settings
from django.urls import reverse

from funds import budget, lifecycle, registry
from funds.models import AccountKind, Direction, EntrySource, EntryStatus, FundAccount, LedgerEntry
from funds.tests import FakeProvider, entry, make_user
from profile.groups import GROUP_FINANCE, GROUP_TSP


def budget_of(owner):
    return Decimal('1000.00'), 'EUR'


def none_of(owner):
    return None


def dollars(owner):
    return Decimal('1000.00'), 'USD'


def gift(account, amount):
    """Money a donor paid in: no movement from the main account."""
    return entry(account, amount, Direction.IN, status=EntryStatus.MATCHED, source=EntrySource.WEBHOOK,
                 description='Donation')


@override_settings(FUNDS_EVENT_BUDGET=f'{__name__}.budget_of', FUNDS_CLOSE_CHECKS=[], FUNDS_ACCOUNT_NAME='')
class BudgetTests(TestCase):
    def setUp(self):
        registry.reset()
        self.bank = FakeProvider()
        registry.register_provider(self.bank)
        registry._loaded = True
        self.addCleanup(registry.reset)
        self.owner = User.objects.create_user('gala', 'g@example.org', 'pw')
        self.main = FundAccount.objects.create(label='Main EUR', kind=AccountKind.MAIN, currency='EUR',
                                               provider='fake', external_id='main')
        self.jar = FundAccount.objects.create(
            label='DE-EUR:gala', kind=AccountKind.EVENT, currency='EUR', provider='fake', external_id='j1',
            owner_type=ContentType.objects.get_for_model(User), owner_id=self.owner.pk)
        self.client.force_login(make_user('fin', GROUP_FINANCE))

    def fund(self, amount):
        lifecycle.fund_account(self.jar, Decimal(amount))

    # ---- the position ----
    def test_funding_past_the_budget_is_excess_funding(self):
        self.fund('1200.00')
        here = budget.position(self.jar)
        self.assertEqual((here.funded, here.other, here.over, here.funding_excess, here.donation_excess),
                         (Decimal('1200'), Decimal('0'), Decimal('200'), Decimal('200'), Decimal('0')))

    def test_over_because_of_donations_is_not_excess_funding(self):
        self.fund('900.00')
        gift(self.jar, '300.00')
        here = budget.position(self.jar)
        self.assertEqual((here.over, here.funding_excess, here.donation_excess), (Decimal('200'), 0, Decimal('200')))

    def test_a_mixture_is_split(self):
        self.fund('1200.00')
        gift(self.jar, '300.00')
        here = budget.position(self.jar)
        self.assertEqual((here.over, here.funding_excess, here.donation_excess),
                         (Decimal('500'), Decimal('200'), Decimal('300')))

    def test_under_budget_shows_what_is_left_to_cover(self):
        self.fund('400.00')
        here = budget.position(self.jar)
        self.assertEqual((here.over, here.room), (0, Decimal('600')))

    def test_no_budget_or_another_currency_compares_nothing(self):
        for path in (f'{__name__}.none_of', f'{__name__}.dollars', ''):
            with self.subTest(path), override_settings(FUNDS_EVENT_BUDGET=path):
                self.assertIsNone(budget.position(self.jar))
                self.assertEqual(budget.fund_warning(self.jar, Decimal('5000')), '')

    # ---- warn when funding ----
    def post_fund(self, amount, **extra):
        return self.client.post(reverse('funds:fund', args=[self.jar.pk]), {'amount': amount, **extra}, follow=True)

    def test_funding_past_the_budget_warns_and_moves_nothing(self):
        page = self.post_fund('1500')
        self.assertContains(page, '500.00 above its budget')
        self.assertContains(page, 'Fund even though it is over budget')
        self.assertEqual(self.jar.balance, 0)

    def test_the_tick_lets_it_through_and_is_audited(self):
        page = self.post_fund('1500', over_budget_ok='on')
        self.assertContains(page, 'Moved 1500 EUR')
        self.assertEqual(self.jar.balance, Decimal('1500'))

    def test_donations_count_towards_the_limit(self):
        gift(self.jar, '900.00')
        self.assertContains(self.post_fund('200'), '100.00 above its budget')
        self.assertEqual(self.jar.balance, Decimal('900'))

    def test_funding_within_the_budget_is_not_questioned(self):
        self.assertContains(self.post_fund('1000'), 'Moved 1000 EUR')

    def test_a_broken_budget_hook_never_stops_funding(self):
        with override_settings(FUNDS_EVENT_BUDGET='no.such.hook'):
            self.assertContains(self.post_fund('50'), 'Moved 50 EUR')

    # ---- show it ----
    def test_the_account_page_shows_the_budget_and_whether_donations_or_funding_caused_an_excess(self):
        self.fund('1200.00')
        page = self.client.get(reverse('funds:account', args=[self.jar.pk]))
        self.assertContains(page, 'Against the event budget')
        self.assertContains(page, '200.00 from funding')
        self.assertContains(page, 'Return 200.00 EUR to the main account')
        self.assertContains(self.client.get(reverse('funds:overview')), 'Over budget')

    def test_donations_over_budget_are_shown_as_good_news_with_nothing_to_return(self):
        self.fund('900.00')
        gift(self.jar, '300.00')
        page = self.client.get(reverse('funds:account', args=[self.jar.pk]))
        self.assertContains(page, 'all from donations')
        self.assertNotContains(page, 'to the main account</button>')
        self.assertContains(self.client.get(reverse('funds:overview')), 'Donations over budget')

    # ---- return the excess ----
    def test_returning_moves_only_the_excess_funding_and_keeps_donations(self):
        self.fund('1200.00')
        gift(self.jar, '300.00')
        self.assertEqual(lifecycle.return_excess(self.jar), Decimal('200.00'))
        self.assertEqual(self.jar.balance, Decimal('1300'))
        self.assertTrue(LedgerEntry.objects.filter(account=self.main, direction=Direction.IN,
                                                   description__startswith='Excess over budget').exists())
        self.assertEqual(budget.position(self.jar).funding_excess, 0)

    def test_there_is_nothing_to_return_when_only_donations_are_over(self):
        self.fund('900.00')
        gift(self.jar, '300.00')
        with self.assertRaisesMessage(lifecycle.LifecycleError, 'Nothing to return'):
            lifecycle.return_excess(self.jar)

    def test_the_button_returns_it_once_even_if_pressed_twice(self):
        self.fund('1200.00')
        url = reverse('funds:return_excess', args=[self.jar.pk])
        self.assertContains(self.client.post(url, {'movement_id': 'r1'}, follow=True), 'Returned 200.00 EUR')
        self.client.post(url, {'movement_id': 'r1'}, follow=True)
        self.assertEqual(self.jar.balance, Decimal('1000'))

    def test_only_finance_may_return_excess(self):
        self.fund('1200.00')
        self.client.force_login(make_user('tsp', GROUP_TSP))
        self.client.post(reverse('funds:return_excess', args=[self.jar.pk]))
        self.assertEqual(self.jar.balance, Decimal('1200'))


    def test_the_wizard_warns_too(self):
        url = reverse('funds:setup', args=['auth', 'user', self.owner.pk])
        with override_settings(FUNDS_EVENTS='funds.test_setup.events'):
            page = self.client.post(url, {'action': 'fund', 'amount': '1500'}, follow=True)
            self.assertContains(page, '500.00 above its budget')
            self.assertEqual(self.jar.balance, 0)
            self.client.post(url, {'action': 'fund', 'amount': '1500', 'over_budget_ok': 'on'}, follow=True)
        self.assertEqual(self.jar.balance, Decimal('1500'))
