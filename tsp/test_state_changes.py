from unittest import mock

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from payments.models import PaymentRecord
from payments.services import PaymentService
from profile.groups import GROUP_FINANCE
from tsp.models import Expense, RequestState, StateHistory, TravelRequest
from tsp.services.state_machine import StateTransitionError, transition_request
from tsp.test_advances import make_request
from tsp.tests import make_committee, make_requester, make_user


class StateChangeTests(TestCase):
    def setUp(self):
        self.owner = make_requester('changeowner')
        self.committee = make_committee('changechair')

    def approve(self, request, **data):
        self.client.force_login(self.committee)
        expense = request.expenses.first()
        response = self.client.post(reverse('request_approve', args=[request.pk]), {
            'expense_id': [expense.pk], f'approved_amount_{expense.pk}': '100',
            f'approved_currency_{expense.pk}': 'EUR', **data}, follow=True)
        request.refresh_from_db()
        return response

    def test_a_change_made_on_an_old_copy_is_refused(self):
        request = make_request(self.owner, RequestState.SUBMITTED)
        old_copy = TravelRequest.objects.get(pk=request.pk)
        transition_request(request, RequestState.CANCELLED, self.owner)
        with self.assertRaises(StateTransitionError):
            transition_request(old_copy, RequestState.APPROVED, self.committee)
        request.refresh_from_db()
        self.assertEqual(request.state, RequestState.CANCELLED)

    def test_a_request_being_paid_cannot_be_cancelled(self):
        finance = make_user('changefinance', [GROUP_FINANCE])
        request = make_request(self.owner, RequestState.SUBMITTED_FOR_PAYMENT, actual='100')
        service = PaymentService()
        service._sending_record(request, 'wise-api', service.build_payment_request(request), finance)
        self.client.force_login(self.owner)
        self.client.post(reverse('request_cancel', args=[request.pk]))
        request.refresh_from_db()
        self.assertEqual(request.state, RequestState.SUBMITTED_FOR_PAYMENT)

    def test_an_expense_added_while_the_reviewer_reads_is_not_approved_unseen(self):
        request = make_request(self.owner, RequestState.SUBMITTED)
        added = Expense.objects.create(request=request, category='hotel', description='Hotel',
                                       estimated_amount=200, estimated_currency='EUR')
        with mock.patch.object(type(request.expenses), 'first', return_value=request.expenses.exclude(pk=added.pk).get()):
            response = self.approve(request)
        self.assertContains(response, 'has added an expense')
        self.assertEqual(request.state, RequestState.SUBMITTED)

    def test_an_advance_that_is_not_a_number_is_refused(self):
        request = make_request(self.owner, RequestState.SUBMITTED)
        response = self.approve(request, advance_amount='nan', advance_currency='EUR')
        self.assertContains(response, 'not a number')
        self.assertEqual(request.state, RequestState.SUBMITTED)

    def test_a_draft_cannot_be_submitted_once_the_event_is_closed(self):
        request = make_request(self.owner, RequestState.DRAFT)
        request.event.accepting_requests = False
        request.event.save()
        self.client.force_login(self.owner)
        response = self.client.post(reverse('request_submit', args=[request.pk]), follow=True)
        self.assertContains(response, 'no longer taking requests')
        request.refresh_from_db()
        self.assertEqual(request.state, RequestState.DRAFT)

    def test_the_queue_is_ordered_by_when_each_was_submitted(self):
        first_drafted = make_request(self.owner, RequestState.SUBMITTED)
        first_submitted = make_request(make_requester('changeother'), RequestState.SUBMITTED)
        for request, days in ((first_drafted, 1), (first_submitted, 5)):
            entry = StateHistory.objects.create(request=request, to_state=RequestState.SUBMITTED, user=request.user)
            StateHistory.objects.filter(pk=entry.pk).update(created_at=timezone.now() - timezone.timedelta(days=days))
        self.client.force_login(self.committee)
        page = self.client.get(reverse('dashboard'))
        self.assertEqual([r.pk for r in page.context['pending']], [first_submitted.pk, first_drafted.pk])

    def test_an_id_that_is_not_a_number_does_not_crash_the_batch(self):
        self.client.force_login(self.committee)
        response = self.client.post(reverse('request_batch_review'), {'request_ids': ['x'], 'action': 'approve'})
        self.assertRedirects(response, reverse('dashboard'))


class PaidTotalsTests(TestCase):
    def test_the_advance_counts_in_what_was_paid(self):
        request = make_request(make_requester('totalsowner'), RequestState.PAID, actual='500')
        for purpose, amount in (('advance', 300), ('payment', 200)):
            PaymentRecord.objects.create(content_object=request, gateway_id='manual', amount=amount, currency='EUR',
                                         reference='T', status='completed', purpose=purpose)
        self.assertEqual(request.totals_paid(), [('EUR', 500)])
        self.client.force_login(make_user('totalsfinance', [GROUP_FINANCE]))
        self.assertContains(self.client.get(reverse('reports') + '?format=csv'), ',500.00,EUR,')
