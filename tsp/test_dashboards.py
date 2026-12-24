from decimal import Decimal
from unittest import mock

from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from payments.models import PaymentRecord
from profile.groups import GROUP_FINANCE, GROUP_REQUESTER, GROUP_TSP
from tsp.models import Expense, RequestState, TravelRequest
from tsp.test_advances import make_request
from tsp.test_request_payments import paid_request, payment_for
from tsp.tests import make_event, make_user


class DashboardTotalsTests(TestCase):
    """Totals keep their currencies apart and count only money that moved."""

    def test_approved_funds_are_shown_per_currency(self):
        owner = make_user('totalsowner', [GROUP_REQUESTER])
        chair = make_user('totalschair', [GROUP_TSP])
        event = make_event()
        for currency, amount in (('INR', 9000), ('EUR', 90)):
            req = TravelRequest.objects.create(
                user=owner, event=event, state=RequestState.APPROVED, description='T')
            Expense.objects.create(
                request=req, category='flight', description='F',
                estimated_amount=amount, estimated_currency=currency,
                approved_amount=amount, approved_currency=currency)
        self.client.force_login(chair)
        page = self.client.get(reverse('dashboard'))
        self.assertContains(page, '9,000 INR')
        self.assertContains(page, '90 EUR')
        self.assertNotContains(page, '€')

    def test_failed_transfers_do_not_count_as_paid(self):
        owner = make_user('paidowner', [GROUP_REQUESTER])
        finance = make_user('paidfinance', [GROUP_FINANCE])
        req = TravelRequest.objects.create(
            user=owner, event=make_event(), state=RequestState.PAID, description='T')
        for status, amount in (('completed', 40), ('failed', 500)):
            PaymentRecord.objects.create(
                content_object=req, gateway_id='manual', amount=amount,
                currency='EUR', status=status, processed_by=finance)
        self.client.force_login(finance)
        page = self.client.get(reverse('dashboard'))
        self.assertContains(page, '40 EUR')
        self.assertNotContains(page, '540')


class DashboardQueryTests(TestCase):
    """The dashboard asks the database the same amount however many requests it lists."""

    def setUp(self):
        self.staff = make_user('dashboardstaff', [GROUP_TSP, GROUP_FINANCE])
        self.event = make_event()

    def add_requests(self, count):
        states = (RequestState.SUBMITTED, RequestState.SUBMITTED_FOR_PAYMENT, RequestState.PAID)
        for i in range(count):
            owner = make_user(f'dashboardowner{TravelRequest.objects.count()}', [GROUP_REQUESTER])
            req = TravelRequest.objects.create(user=owner, event=self.event, state=states[i % 3], description='T')
            Expense.objects.create(request=req, category='flight', description='F', estimated_amount=10,
                                   estimated_currency='EUR', approved_amount=10, approved_currency='EUR')

    def queries_for_dashboard(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        self.client.force_login(self.staff)
        with CaptureQueriesContext(connection) as captured:
            self.assertEqual(self.client.get(reverse('dashboard')).status_code, 200)
        return len(captured)

    def test_more_requests_do_not_mean_more_queries(self):
        self.add_requests(3)
        self.queries_for_dashboard()  # The first visit fills caches the later ones read.
        few = self.queries_for_dashboard()
        self.add_requests(9)
        self.assertEqual(self.queries_for_dashboard(), few)

    def test_a_changed_group_is_seen_at_once(self):
        from profile.groups import user_in_group
        self.assertFalse(user_in_group(self.staff, GROUP_REQUESTER))
        from django.contrib.auth.models import Group
        self.staff.groups.add(Group.objects.get(name=GROUP_REQUESTER))
        self.assertTrue(user_in_group(self.staff, GROUP_REQUESTER))


class ReportQueryTests(TestCase):
    """The reports page asks the database the same amount however many rows it shows."""

    def setUp(self):
        self.finance = make_user('reportsfinance', [GROUP_FINANCE])
        self.event = make_event()

    def add_requests(self, count):
        for i in range(count):
            owner = make_user(f'reportowner{TravelRequest.objects.count()}', [GROUP_REQUESTER])
            req = TravelRequest.objects.create(user=owner, event=self.event, state=RequestState.PAID, description='T')
            Expense.objects.create(request=req, category='flight', description='F', estimated_amount=10,
                                   estimated_currency='EUR', approved_amount=10, approved_currency='EUR')
            PaymentRecord.objects.create(
                content_type=ContentType.objects.get_for_model(req), object_id=req.pk, gateway_id='manual',
                amount=10, currency='EUR', status='completed', reference=req.reference,
                recipient_name='x', recipient_email='x@example.org')

    def queries_for_csv(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        self.client.force_login(self.finance)
        with CaptureQueriesContext(connection) as captured:
            self.assertEqual(self.client.get(reverse('reports'), {'format': 'csv'}).status_code, 200)
        return len(captured)

    def test_more_rows_do_not_mean_more_queries(self):
        self.add_requests(2)
        few = self.queries_for_csv()
        self.add_requests(8)
        self.assertEqual(self.queries_for_csv(), few)


class SettledTotalsTests(TestCase):
    """Only money that actually went out counts as paid."""

    def test_failed_payments_and_exports_are_left_out(self):
        req = paid_request(make_user('totalsowner', [GROUP_REQUESTER]))
        payment_for(req, amount=Decimal('33'), status='failed')
        payment_for(req, amount=Decimal('50'), status='exported', gateway_id='wise-csv')
        payment_for(req, amount=Decimal('40'), status='success')
        self.assertEqual(req.event.paid_by_currency(), [('EUR', Decimal('40.00'))])
        self.assertEqual(req.settled_payment.amount, Decimal('40.00'))

        self.client.force_login(make_user('totalsfinance', [GROUP_FINANCE]))
        csv = self.client.get(reverse('reports'), {'format': 'csv'}).content.decode()
        self.assertIn(',40.00,EUR,', csv)
        self.assertNotIn(',33.00,', csv)


class FinanceDashboardTests(TestCase):

    def test_recently_paid_links_to_the_request(self):
        travel_request = make_request(make_user('traveller', [GROUP_REQUESTER]), RequestState.PAID)
        self.client.force_login(make_user('counter', [GROUP_FINANCE]))
        response = self.client.get(reverse('dashboard'))
        self.assertContains(response, reverse('request_detail', args=[travel_request.pk]))


class EventMoneyTests(TestCase):

    def test_each_stage_shows_its_requests_and_money(self):
        from tsp.views import _event_money
        owner = make_user('traveller', [GROUP_REQUESTER])
        first = make_request(owner, RequestState.DRAFT, amount='100')
        event = first.event
        for state, amount in ((RequestState.SUBMITTED, '200'), (RequestState.APPROVED, '300'),
                              (RequestState.ACCEPTED, '50'), (RequestState.REJECTED, '999')):
            other = make_request(owner, state, amount=amount)
            other.event = event
            other.save()
        row = next(r for r in _event_money() if r['event'] == event)
        draft, requested, approved, paid = row['stages']
        self.assertEqual((draft['count'], draft['money']), (1, [('EUR', Decimal('100'))]))
        self.assertEqual((requested['count'], requested['money']), (1, [('EUR', Decimal('200'))]))
        self.assertEqual((approved['count'], approved['money']), (2, [('EUR', Decimal('350'))]))
        self.assertEqual(paid['count'], 0)

    def test_finance_sees_the_table(self):
        make_request(make_user('traveller', [GROUP_REQUESTER]), RequestState.SUBMITTED)
        self.client.force_login(make_user('counter', [GROUP_FINANCE]))
        self.assertContains(self.client.get(reverse('dashboard')), 'Money by event')


@override_settings(WISE_BALANCE_FETCH=True)
class WiseBalanceTests(TestCase):

    def setUp(self):
        cache.delete('wise-balance')

    def test_finance_sees_the_wise_balance(self):
        wise = mock.Mock()
        wise.list_balances.return_value = [
            {'amount': {'value': 0, 'currency': 'AUD'}},
            {'amount': {'value': 1500.5, 'currency': 'USD'}},
            {'amount': {'value': 926814.02, 'currency': 'EUR'}},
        ]
        self.client.force_login(make_user('counter', [GROUP_FINANCE]))
        with mock.patch('payments.gateways.wise_api.get_wise_client', return_value=wise):
            response = self.client.get(reverse('dashboard'))
        self.assertEqual(response.context['wise_balance'],
                         [('EUR', Decimal('926814.02'), 'EUR balance'), ('USD', Decimal('1500.5'), 'USD balance')])
        self.assertContains(response, 'Wise balance')
        self.assertContains(response, '€926,814.02')
        self.assertContains(response, '$1,500.50')

    def test_a_wise_outage_does_not_break_the_dashboard(self):
        from payments.gateways.wise_api import WiseApiError
        wise = mock.Mock()
        wise.list_balances.side_effect = WiseApiError('down', 503)
        self.client.force_login(make_user('counter', [GROUP_FINANCE]))
        with mock.patch('payments.gateways.wise_api.get_wise_client', return_value=wise):
            self.assertContains(self.client.get(reverse('dashboard')), 'Wise did not answer')


class ShortfallTests(TestCase):

    def test_an_upcoming_budget_bigger_than_the_balance_is_flagged(self):
        from tsp.views import _event_money, _shortfalls
        event = make_request(make_user('traveller', [GROUP_REQUESTER]), RequestState.SUBMITTED).event
        event.budget, event.budget_currency = Decimal('10000'), 'EUR'
        event.save()
        self.assertEqual(_shortfalls(_event_money(), [('EUR', Decimal('8000'))]),
                         [('EUR', Decimal('10000'), Decimal('8000'), Decimal('2000'))])
        self.assertEqual(_shortfalls(_event_money(), [('EUR', Decimal('12000'))]), [])
        self.assertEqual(_shortfalls(_event_money(), None), [])
        # Two balances in one currency count together, not just the last one.
        self.assertEqual(_shortfalls(_event_money(), [('EUR', Decimal('23529')), ('EUR', Decimal('1'))]), [])

    def test_an_event_without_a_budget_counts_what_is_asked_for(self):
        from tsp.views import _event_money, _shortfalls
        make_request(make_user('traveller', [GROUP_REQUESTER]), RequestState.SUBMITTED, amount='900')
        self.assertEqual(_shortfalls(_event_money(), [('EUR', Decimal('100'))])[0][3], Decimal('800'))
