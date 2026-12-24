from datetime import date
from decimal import Decimal

from django.test import TestCase, skipUnlessDBFeature
from django.urls import reverse

from profile.groups import GROUP_REQUESTER, GROUP_TSP
from tsp.models import Event, Expense, RequestState, TravelRequest
from tsp.test_advances import make_request
from tsp.test_request_payments import paid_request
from tsp.tests import make_event, make_user


class ReviewTests(TestCase):
    """What the committee approves has to make sense, and come from someone else."""

    def setUp(self):
        self.owner = make_user('reviewowner', [GROUP_REQUESTER])
        self.chair = make_user('reviewchair', [GROUP_TSP])
        self.event = make_event()

    def submitted(self, user=None, event=None, estimate=100):
        req = TravelRequest.objects.create(
            user=user or self.owner, event=event or self.event,
            state=RequestState.SUBMITTED, description='T')
        Expense.objects.create(
            request=req, category='flight', description='Flight',
            estimated_amount=estimate, estimated_currency='EUR')
        return req

    def approve(self, req, amount, currency='EUR', as_user=None, **extra):
        self.client.force_login(as_user or self.chair)
        exp = req.expenses.first()
        return self.client.post(reverse('request_approve', args=[req.pk]), {
            'notes': 'ok', 'expense_id': [str(exp.pk)],
            f'approved_amount_{exp.pk}': amount, f'approved_currency_{exp.pk}': currency, **extra})

    def assert_untouched(self, req):
        req.refresh_from_db()
        self.assertEqual(req.state, RequestState.SUBMITTED)
        self.assertIsNone(req.expenses.first().approved_amount)

    def test_a_negative_approval_is_refused_and_saves_nothing(self):
        req = self.submitted()
        self.approve(req, '-500')
        self.assert_untouched(req)

    def test_a_currency_not_offered_is_refused(self):
        for currency in ('ZZZ', 'abc<script>'):
            with self.subTest(currency=currency):
                req = self.submitted()
                self.approve(req, '100', currency)
                self.assert_untouched(req)

    def test_a_refused_over_budget_approval_leaves_the_budget_alone(self):
        event = Event.objects.create(
            name='Budgeted', location='X', budget=Decimal('100'), budget_currency='EUR',
            start_date=date(2099, 1, 1), end_date=date(2099, 1, 2))
        big = self.submitted(event=event, estimate=500)
        self.approve(big, '500')
        self.assert_untouched(big)
        self.assertEqual(event.budget_remaining(), Decimal('100'))

        small = self.submitted(event=event, estimate=50)
        self.approve(small, '50')
        small.refresh_from_db()
        self.assertEqual(small.state, RequestState.APPROVED)

    @skipUnlessDBFeature('has_select_for_update')
    def test_an_approval_holds_the_events_budget_until_it_commits(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        req = self.submitted()
        with CaptureQueriesContext(connection) as queries:
            self.approve(req, '50')
        table = Event._meta.db_table
        self.assertTrue(any('FOR UPDATE' in q['sql'] and f'FROM "{table}"' in q['sql'] for q in queries))

    def test_approving_a_request_that_has_moved_on_changes_no_amounts(self):
        req = self.submitted()
        req.state = RequestState.PAID
        req.save()
        exp = req.expenses.first()
        exp.approved_amount, exp.approved_currency = Decimal('100'), 'EUR'
        exp.save()
        self.approve(req, '999')
        exp.refresh_from_db()
        self.assertEqual(exp.approved_amount, Decimal('100'))

    def test_a_committee_member_cannot_approve_their_own_request(self):
        both = make_user('reviewboth', [GROUP_REQUESTER, GROUP_TSP])
        req = self.submitted(user=both)
        self.approve(req, '100', as_user=both)
        self.assert_untouched(req)

    def test_a_committee_member_cannot_reject_their_own_request(self):
        both = make_user('rejectboth', [GROUP_REQUESTER, GROUP_TSP])
        req = self.submitted(user=both)
        self.client.force_login(both)
        self.client.post(reverse('request_reject', args=[req.pk]), {'notes': 'no'})
        req.refresh_from_db()
        self.assertEqual(req.state, RequestState.SUBMITTED)

    def test_a_batch_skips_the_reviewers_own_requests(self):
        both = make_user('batchboth', [GROUP_REQUESTER, GROUP_TSP])
        own = self.submitted(user=both)
        other = self.submitted()
        self.client.force_login(both)
        self.client.post(reverse('request_batch_review'), {
            'action': 'approve', 'request_ids': [own.pk, other.pk]})
        own.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(own.state, RequestState.SUBMITTED)
        self.assertEqual(other.state, RequestState.APPROVED)

    def test_a_batch_does_not_approve_past_the_budget(self):
        event = Event.objects.create(
            name='Tight', location='X', budget=Decimal('100'), budget_currency='EUR',
            start_date=date(2099, 1, 1), end_date=date(2099, 1, 2))
        fits = self.submitted(event=event, estimate=80)
        over = self.submitted(event=event, estimate=80)
        self.client.force_login(self.chair)
        self.client.post(reverse('request_batch_review'), {
            'action': 'approve', 'request_ids': [fits.pk, over.pk]})
        states = sorted(TravelRequest.objects.filter(pk__in=[fits.pk, over.pk])
                        .values_list('state', flat=True))
        self.assertEqual(states, [RequestState.APPROVED, RequestState.SUBMITTED])
        self.assertEqual(event.budget_remaining(), Decimal('20'))


class AmountValidationTests(TestCase):
    """Money fields refuse values that make no sense, not just in the browser."""

    def setUp(self):
        self.owner = make_user('amountowner', [GROUP_REQUESTER])
        self.event = make_event()

    def test_a_request_cannot_estimate_zero_or_less(self):
        self.client.force_login(self.owner)
        for amount in ('-50', '0'):
            with self.subTest(amount=amount):
                self.client.post(reverse('request_create'), {
                    'event': self.event.pk, 'description': 'T',
                    'expenses-TOTAL_FORMS': '1', 'expenses-INITIAL_FORMS': '0',
                    'expenses-MIN_NUM_FORMS': '1', 'expenses-MAX_NUM_FORMS': '1000',
                    'expenses-0-category': 'flight', 'expenses-0-description': 'Flight',
                    'expenses-0-estimated_amount': amount, 'expenses-0-estimated_currency': 'EUR'})
                self.assertFalse(Expense.objects.filter(estimated_amount=Decimal(amount)).exists())

    def test_an_actual_cost_cannot_be_negative(self):
        req = TravelRequest.objects.create(
            user=self.owner, event=self.event, state=RequestState.ACCEPTED, description='T')
        exp = Expense.objects.create(
            request=req, category='flight', description='Flight',
            estimated_amount=100, estimated_currency='EUR',
            approved_amount=100, approved_currency='EUR')
        self.client.force_login(self.owner)
        self.client.post(reverse('request_actuals', args=[req.pk]), {
            'expenses-TOTAL_FORMS': '1', 'expenses-INITIAL_FORMS': '1',
            'expenses-MIN_NUM_FORMS': '0', 'expenses-MAX_NUM_FORMS': '1000',
            'expenses-0-id': str(exp.pk), 'expenses-0-actual_amount': '-40',
            'expenses-0-actual_currency': 'EUR'})
        exp.refresh_from_db()
        self.assertIsNone(exp.actual_amount)


class ApprovalShareTests(TestCase):
    """An event that covers part of each request starts every review there."""

    def setUp(self):
        self.event = make_event()
        self.event.approval_percent = 69
        self.event.save()
        self.owner = make_user('shareowner', [GROUP_REQUESTER])
        self.committee = make_user('sharecommittee', [GROUP_TSP])
        self.req = TravelRequest.objects.create(
            user=self.owner, event=self.event, state=RequestState.SUBMITTED, description='T')
        self.expense = Expense.objects.create(
            request=self.req, category='flight', description='F',
            estimated_amount=Decimal('200'), estimated_currency='EUR')

    def test_the_review_form_starts_at_the_events_share(self):
        self.client.force_login(self.committee)
        html = self.client.get(reverse('request_detail', args=[self.req.pk])).content.decode()
        self.assertIn('value="138.00"', html)
        self.assertIn('data-full="200', html)
        self.assertIn('value="69"', html)

    def test_batch_approval_applies_the_share(self):
        self.client.force_login(self.committee)
        self.client.post(reverse('request_batch_review'), {'request_ids': [self.req.pk], 'action': 'approve'})
        self.expense.refresh_from_db()
        self.assertEqual(self.expense.approved_amount, Decimal('138.00'))

    def test_the_share_cannot_exceed_everything(self):
        from django.core.exceptions import ValidationError
        self.event.approval_percent = 101
        with self.assertRaises(ValidationError):
            self.event.full_clean()


class ApprovalPercentRecordTests(TestCase):
    """The share the committee approved at stays on the request for everyone to see."""

    setUp = ApprovalShareTests.setUp

    def test_the_share_chosen_on_the_form_is_stored_and_shown(self):
        self.client.force_login(self.committee)
        self.client.post(reverse('request_approve', args=[self.req.pk]), {
            'expense_id': [str(self.expense.pk)],
            f'approved_amount_{self.expense.pk}': '160.00',
            f'approved_currency_{self.expense.pk}': 'EUR',
            'approval_percent': '80',
        })
        self.req.refresh_from_db()
        self.assertEqual((self.req.state, self.req.approval_percent), (RequestState.APPROVED, 80))
        self.client.force_login(self.owner)
        html = self.client.get(reverse('request_detail', args=[self.req.pk])).content.decode()
        self.assertIn('Approved at 80% of what was asked for.', html)

    def test_batch_approval_records_the_events_share(self):
        self.client.force_login(self.committee)
        self.client.post(reverse('request_batch_review'), {'request_ids': [self.req.pk], 'action': 'approve'})
        self.req.refresh_from_db()
        self.assertEqual(self.req.approval_percent, 69)


class ApprovalAmountTests(TestCase):
    """Every line needs an amount the committee actually typed."""

    def setUp(self):
        self.committee = make_user('amountcommittee', [GROUP_TSP])
        self.req = paid_request(make_user('amountowner', [GROUP_REQUESTER]), RequestState.SUBMITTED)
        self.expense = Expense.objects.create(
            request=self.req, category='flight', description='F',
            estimated_amount=Decimal('100'), estimated_currency='EUR')

    def approve(self, amount):
        self.client.force_login(self.committee)
        return self.client.post(reverse('request_approve', args=[self.req.pk]), {
            'expense_id': [str(self.expense.pk)],
            f'approved_amount_{self.expense.pk}': amount,
            f'approved_currency_{self.expense.pk}': 'EUR',
        }, follow=True)

    def test_a_blank_or_unreadable_amount_refuses_the_approval(self):
        for amount in ('', '73,62', 'abc'):
            with self.subTest(amount=amount):
                response = self.approve(amount)
                self.req.refresh_from_db()
                self.assertEqual(self.req.state, RequestState.SUBMITTED)
                self.assertContains(response, 'Enter an approved amount for Flight')


class ReviewButtonTests(TestCase):

    def test_a_request_under_review_offers_reject_but_not_cancel(self):
        travel_request = make_request(make_user('traveller', [GROUP_REQUESTER]), RequestState.SUBMITTED)
        self.client.force_login(make_user('reviewer', [GROUP_TSP]))
        response = self.client.get(reverse('request_detail', args=[travel_request.pk]))
        self.assertContains(response, 'Reject Request')
        self.assertNotContains(response, 'Cancel Request')


class BulkApproveTests(TestCase):

    def test_approving_everything_selected_says_so(self):
        owner = make_user('traveller', [GROUP_REQUESTER])
        ids = [make_request(owner, RequestState.SUBMITTED).pk for _ in range(2)]
        self.client.force_login(make_user('reviewer', [GROUP_TSP]))
        response = self.client.post(
            reverse('request_batch_review'), {'request_ids': ids, 'action': 'approve'}, follow=True,
        )
        self.assertContains(response, 'All selected requests approved.')
