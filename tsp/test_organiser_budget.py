from django.test import TestCase
from django.urls import reverse

from tsp.models import Expense, RequestState, TravelRequest
from tsp.tests import make_committee, make_event, make_requester


class OrganiserBudgetCurrencyTests(TestCase):
    """An organiser cannot get past the event's budget by approving in another currency."""

    def setUp(self):
        self.organiser = make_requester('currencyorganiser')
        self.event = make_event()
        self.event.budget, self.event.budget_currency = 100, 'EUR'
        self.event.save()
        self.event.organizers.add(self.organiser)
        self.request = TravelRequest.objects.create(
            user=make_requester('currencyowner'), event=self.event, description='T', state=RequestState.SUBMITTED)
        self.expense = Expense.objects.create(
            request=self.request, category='flight', description='Flight',
            estimated_amount=5000, estimated_currency='USD')

    def approve(self, user, amount, currency):
        self.client.force_login(user)
        self.client.post(reverse('request_approve', args=[self.request.pk]), {
            'expense_id': [self.expense.pk], f'approved_amount_{self.expense.pk}': amount,
            f'approved_currency_{self.expense.pk}': currency})
        self.request.refresh_from_db()
        return self.request.state

    def test_one_review_in_another_currency_is_refused(self):
        self.assertEqual(self.approve(self.organiser, '5000', 'USD'), RequestState.SUBMITTED)
        self.expense.refresh_from_db()
        self.assertIsNone(self.expense.approved_amount)

    def test_a_batch_in_another_currency_is_refused(self):
        self.client.force_login(self.organiser)
        self.client.post(reverse('request_batch_review'), {'request_ids': [self.request.pk], 'action': 'approve'})
        self.request.refresh_from_db()
        self.assertEqual(self.request.state, RequestState.SUBMITTED)

    def test_the_budgets_own_currency_still_works(self):
        self.assertEqual(self.approve(self.organiser, '80', 'EUR'), RequestState.APPROVED)

    def test_the_committee_can_still_approve_in_another_currency(self):
        self.assertEqual(self.approve(make_committee('currencychair'), '5000', 'USD'), RequestState.APPROVED)
