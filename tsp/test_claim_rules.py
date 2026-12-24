from decimal import Decimal

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from tsp.models import ExchangeRate, RequestState
from tsp.test_advances import add_documents, make_request
from tsp.tests import make_committee, make_requester


class EarlyClaimTests(TestCase):
    """Claims wait for the event, unless the committee lets one requester go first."""

    def setUp(self):
        self.owner = make_requester('earlyowner')
        self.committee = make_committee('earlychair')
        self.request = make_request(self.owner, RequestState.ACCEPTED, actual='400')
        self.request.event.start_date = timezone.now().date() + timezone.timedelta(days=30)
        self.request.event.end_date = self.request.event.start_date
        self.request.event.save()
        add_documents(self.request)

    def claim(self):
        self.client.force_login(self.owner)
        self.client.post(reverse('request_submit_for_payment', args=[self.request.pk]))
        self.request.refresh_from_db()
        return self.request.state

    def allow(self, user, allow='1'):
        self.client.force_login(user)
        return self.client.post(reverse('request_early_claim', args=[self.request.pk]), {'allow': allow})

    def test_a_claim_waits_for_the_event(self):
        self.assertEqual(self.claim(), RequestState.ACCEPTED)
        self.request.event.start_date = timezone.now().date()
        self.request.event.save()
        self.assertEqual(self.claim(), RequestState.SUBMITTED_FOR_PAYMENT)

    def test_the_committee_can_let_someone_claim_early(self):
        self.allow(self.committee)
        self.assertEqual(mail.outbox[-1].to, [self.owner.email])
        self.assertEqual(self.claim(), RequestState.SUBMITTED_FOR_PAYMENT)

    def test_the_committee_can_take_that_back(self):
        self.allow(self.committee)
        self.allow(self.committee, '0')
        self.assertEqual(self.claim(), RequestState.ACCEPTED)

    def test_an_upload_only_offers_submitting_once_claims_are_open(self):
        def upload():
            self.client.force_login(self.owner)
            file = SimpleUploadedFile('receipt.pdf', b'%PDF-1.4 receipt')
            return self.client.post(reverse('request_document_upload', args=[self.request.pk]),
                                    {'kind': 'receipt', 'file': file}, follow=True)
        self.assertNotContains(upload(), 'You can now submit')
        self.allow(self.committee)
        self.assertContains(upload(), 'You can now submit')

    def test_a_requester_cannot_allow_it_themselves(self):
        self.allow(self.owner)
        self.request.refresh_from_db()
        self.assertFalse(self.request.early_claim_allowed)


class ApproveNoMoreThanAskedTests(TestCase):
    def setUp(self):
        self.request = make_request(make_requester('capowner'), RequestState.SUBMITTED, amount='100')
        self.expense = self.request.expenses.get()
        self.client.force_login(make_committee('capchair'))

    def approve(self, amount, currency='EUR'):
        self.client.post(reverse('request_approve', args=[self.request.pk]), {
            'expense_id': [self.expense.pk], f'approved_amount_{self.expense.pk}': amount,
            f'approved_currency_{self.expense.pk}': currency})
        self.request.refresh_from_db()
        return self.request.state

    def test_more_than_was_asked_for_is_refused(self):
        self.assertEqual(self.approve('100.01'), RequestState.SUBMITTED)
        self.assertEqual(self.approve('100.00'), RequestState.APPROVED)

    def test_another_currency_does_not_get_past_it(self):
        ExchangeRate.objects.create(date=timezone.localdate(), currency='USD', rate=Decimal('2'))
        self.expense.estimated_currency = 'USD'
        self.expense.save()
        self.assertEqual(self.approve('60'), RequestState.SUBMITTED)
        self.assertEqual(self.approve('50'), RequestState.APPROVED)
