from datetime import timedelta
from unittest import mock

from django.core.cache import caches
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from payments.base import PaymentResult
from payments.gateways.wise import transaction_id_for
from payments.models import PaymentRecord, WiseLogEntry
from payments.services import PaymentService
from payments.views import UNSIGNED_LOGGED_PER_HOUR
from profile.groups import GROUP_FINANCE
from tsp.models import RequestState
from tsp.test_advances import make_request
from tsp.tests import make_requester, make_user


class PaymentRetryTests(TestCase):
    def setUp(self):
        self.finance = make_user('retryfinance', [GROUP_FINANCE])
        self.owner = make_requester('retryowner')
        self.service = PaymentService()

    def sending(self, request):
        payment = self.service.build_payment_request(request)
        return self.service._sending_record(request, 'wise-api', payment, self.finance), transaction_id_for(payment, 1)

    def test_an_advance_whose_send_never_finished_can_be_paid_again(self):
        request = make_request(self.owner, RequestState.ACCEPTED)
        request.advance_amount, request.advance_currency = 100, 'EUR'
        request.advance_requested_at = timezone.now()
        request.save()
        record, _ = self.sending(request)
        with self.assertRaises(ValueError):
            self.service.process_payment(request.pk, 'manual', self.finance)
        PaymentRecord.objects.filter(pk=record.pk).update(created_at=timezone.now() - timedelta(hours=1))
        self.service.process_payment(request.pk, 'manual', self.finance)
        self.assertEqual(sorted(PaymentRecord.objects.values_list('status', flat=True)), ['completed', 'failed'])

    def test_only_a_payment_after_a_failed_transfer_gets_a_new_id(self):
        request = make_request(self.owner, RequestState.SUBMITTED_FOR_PAYMENT, actual='100')
        record, first = self.sending(request)
        _, after_a_crash = self.sending(request)
        self.assertEqual(first, after_a_crash)
        PaymentRecord.objects.filter(pk=record.pk).update(status='cancelled', external_id='7')
        _, after_a_cancel = self.sending(request)
        self.assertNotEqual(first, after_a_cancel)

    def test_a_late_answer_does_not_undo_a_finished_payment(self):
        request = make_request(self.owner, RequestState.SUBMITTED_FOR_PAYMENT, actual='100')
        record, _ = self.sending(request)
        PaymentRecord.objects.filter(pk=record.pk).update(status='processing', external_id='5')
        stale = PaymentRecord.objects.get(pk=record.pk)

        def finish_meanwhile(_):
            PaymentRecord.objects.filter(pk=record.pk).update(status='completed')
            return PaymentResult(status='processing', external_id='5', metadata={})

        with mock.patch('payments.services.get_gateway', return_value=mock.Mock(get_status=finish_meanwhile)):
            self.service.refresh_status(stale)
        record.refresh_from_db()
        self.assertEqual(record.status, 'completed')


class WebhookLogTests(TestCase):
    def test_a_stranger_cannot_fill_the_log(self):
        caches['limits'].clear()
        for _ in range(UNSIGNED_LOGGED_PER_HOUR + 5):
            self.client.post(reverse('payments:wise_webhook'), b'{}', content_type='application/json')
        self.assertEqual(WiseLogEntry.objects.count(), UNSIGNED_LOGGED_PER_HOUR)
