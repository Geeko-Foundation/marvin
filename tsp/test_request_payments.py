from decimal import Decimal
from unittest import mock

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase, override_settings
from django.urls import reverse

from payments.models import PaymentRecord
from payments.services import PaymentService
from profile.groups import GROUP_FINANCE, GROUP_REQUESTER
from tsp.models import RequestState, TravelRequest
from tsp.test_advances import make_request
from tsp.tests import make_event, make_user


def paid_request(owner, state=RequestState.PAID):
    return TravelRequest.objects.create(user=owner, event=make_event(), state=state, description='T')


def payment_for(req, **fields):
    values = dict(
        content_type=ContentType.objects.get_for_model(req), object_id=req.pk, gateway_id='wise-api',
        amount=Decimal('10.00'), currency='EUR', status='success', reference=req.reference,
        recipient_name='x', recipient_email='x@example.org',
    )
    values.update(fields)
    return PaymentRecord.objects.create(**values)


class PaymentSummaryTests(TestCase):
    """The requester sees what reached their account; finance also sees Wise's fee."""

    def test_the_requester_sees_the_conversion_but_not_the_fee(self):
        from django.contrib.contenttypes.models import ContentType
        owner = make_user('summaryowner', [GROUP_REQUESTER])
        req = TravelRequest.objects.create(
            user=owner, event=make_event(), state=RequestState.PAID, description='T')
        PaymentRecord.objects.create(
            content_type=ContentType.objects.get_for_model(req), object_id=req.pk,
            gateway_id='wise-api', amount=Decimal('10.00'), currency='EUR', status='completed',
            external_id='2149871408',
            reference=req.reference, recipient_name='x', recipient_email='x@example.org',
            metadata={'fee': '0.57', 'fee_currency': 'EUR', 'exchange_rate': '103.722',
                      'target_amount': '978.09', 'target_currency': 'INR'})
        self.client.force_login(owner)
        html = self.client.get(reverse('request_detail', args=[req.pk])).content.decode()
        self.assertNotIn("Wise's fee", html)
        self.assertIn('978.09 INR reaches the account', html)
        self.assertIn(f'Wise transfer 2149871408 · reference {req.reference}', html)

        self.client.force_login(make_user('summaryfinance', [GROUP_FINANCE]))
        html = self.client.get(reverse('request_detail', args=[req.pk])).content.decode()
        self.assertIn("Wise's fee of 0.57 EUR was paid by the foundation.", html)


class SandboxPaymentTests(TestCase):
    """A sandbox transfer is never shown as real money paid."""

    def test_the_payment_page_warns_while_wise_is_in_sandbox(self):
        self.client.force_login(make_user('sandboxfinance', [GROUP_FINANCE]))
        with override_settings(WISE_API_SANDBOX=True):
            self.assertContains(self.client.get(reverse('payments:dashboard')), 'move no real money')
        with override_settings(WISE_API_SANDBOX=False):
            self.assertNotContains(self.client.get(reverse('payments:dashboard')), 'move no real money')

    def test_the_history_says_no_money_was_sent(self):
        from tsp.payables import TravelRequestPayableAdapter

        finance = make_user('sandboxpayer', [GROUP_FINANCE])
        req = paid_request(make_user('sandboxowner', [GROUP_REQUESTER]), RequestState.SUBMITTED_FOR_PAYMENT)
        record = payment_for(req, metadata={'sandbox': True}, processed_by=finance)
        TravelRequestPayableAdapter().on_payment_completed(req, record, finance)
        self.assertIn('sandbox, no money sent', req.state_history.get(to_state=RequestState.PAID).notes)


class ReturnedPaymentTests(TestCase):
    """Money that bounces back puts the request back in front of finance."""

    def test_a_bounced_transfer_reopens_the_request_and_alerts_finance(self):
        finance = make_user('bouncefinance', [GROUP_FINANCE])
        req = paid_request(make_user('bounceowner', [GROUP_REQUESTER]))
        record = payment_for(req, external_id='77', processed_by=finance)

        from payments.base import PaymentResult
        gateway = mock.Mock()
        gateway.get_status.return_value = PaymentResult(
            status='failed', external_id='77', metadata={'transfer_status': 'bounced_back'})
        with mock.patch('payments.services.get_gateway', return_value=gateway), \
                mock.patch('profile.services.push_notifications.send_push_to_group') as push:
            PaymentService().refresh_status(record)

        req.refresh_from_db()
        self.assertEqual(req.state, RequestState.SUBMITTED_FOR_PAYMENT)
        self.assertIn('bounced_back', req.state_history.latest('id').notes)
        push.assert_called_once()
        self.assertIsNone(req.settled_payment)

    def test_bounce_states_from_wise_count_as_failed(self):
        from payments.gateways.wise import TRANSFER_STATUS_MAP

        for state in ('funds_refunded', 'bounced_back', 'charged_back'):
            self.assertEqual(TRANSFER_STATUS_MAP[state], 'failed')


class CancelledTransferTests(TestCase):
    """A transfer cancelled in Wise reads as not sent, not as still on its way."""

    def test_the_request_page_says_it_did_not_go_through(self):
        finance = make_user('cancelfinance', [GROUP_FINANCE])
        req = paid_request(make_user('cancelowner', [GROUP_REQUESTER]), state=RequestState.SUBMITTED_FOR_PAYMENT)
        payment_for(req, status='cancelled', external_id='55', processed_by=finance)
        self.client.force_login(finance)
        page = self.client.get(reverse('request_detail', args=[req.pk]))
        self.assertContains(page, 'it was cancelled in Wise')
        self.assertContains(page, 'back in the payment queue')
        self.assertNotContains(page, 'Sending')

    def test_a_cancelled_request_shows_no_transfer_warning(self):
        finance = make_user('cancelledfinance', [GROUP_FINANCE])
        req = paid_request(make_user('cancelledowner', [GROUP_REQUESTER]), state=RequestState.CANCELLED)
        payment_for(req, status='cancelled', external_id='57', processed_by=finance)
        self.client.force_login(finance)
        page = self.client.get(reverse('request_detail', args=[req.pk]))
        self.assertNotContains(page, 'did not go through')
        self.assertNotContains(page, 'Sending')

    def test_a_transfer_still_under_way_says_sending(self):
        finance = make_user('sendfinance', [GROUP_FINANCE])
        req = paid_request(make_user('sendowner', [GROUP_REQUESTER]), state=RequestState.SUBMITTED_FOR_PAYMENT)
        payment_for(req, status='processing', external_id='56', processed_by=finance)
        self.client.force_login(finance)
        self.assertContains(self.client.get(reverse('request_detail', args=[req.pk])), 'Sending')


class FinanceCancelTests(TestCase):

    def setUp(self):
        self.owner = make_user('traveller', [GROUP_REQUESTER])
        self.finance = make_user('counter', [GROUP_FINANCE])
        self.client.force_login(self.finance)

    def cancel(self, travel_request):
        self.client.post(reverse('request_cancel', args=[travel_request.pk]))
        travel_request.refresh_from_db()
        return travel_request.state

    def test_finance_can_cancel_a_request_waiting_for_payment(self):
        travel_request = make_request(self.owner, RequestState.SUBMITTED_FOR_PAYMENT)
        self.assertEqual(self.cancel(travel_request), RequestState.CANCELLED)

    def test_finance_cannot_cancel_before_it_reaches_them(self):
        travel_request = make_request(self.owner, RequestState.ACCEPTED)
        response = self.client.post(reverse('request_cancel', args=[travel_request.pk]))
        self.assertEqual(response.status_code, 403)

    def test_a_payment_under_way_stops_the_cancel(self):
        travel_request = make_request(self.owner, RequestState.SUBMITTED_FOR_PAYMENT)
        PaymentRecord.objects.create(
            content_type=ContentType.objects.get_for_model(travel_request), object_id=travel_request.pk,
            gateway_id='wise-api', amount=Decimal('500'), currency='EUR', recipient_name='T',
            recipient_email='t@example.org', reference=travel_request.reference, status='processing',
        )
        self.assertEqual(self.cancel(travel_request), RequestState.SUBMITTED_FOR_PAYMENT)


class CancelWhilePayingTests(TestCase):

    def test_an_advance_still_being_paid_blocks_the_cancel(self):
        owner = make_user('traveller', [GROUP_REQUESTER])
        travel_request = make_request(owner, RequestState.ACCEPTED)
        PaymentRecord.objects.create(
            content_type=ContentType.objects.get_for_model(travel_request), object_id=travel_request.pk,
            gateway_id='wise-csv', amount=Decimal('100'), currency='EUR', recipient_name='T',
            recipient_email='t@example.org', reference=travel_request.reference,
            status='exported', purpose='advance',
        )
        self.client.force_login(owner)
        self.client.post(reverse('request_cancel', args=[travel_request.pk]))
        travel_request.refresh_from_db()
        self.assertEqual(travel_request.state, RequestState.ACCEPTED)


class FinanceOwnRequestTests(TestCase):

    def test_finance_cannot_settle_their_own_request(self):
        member = make_user('payer', [GROUP_FINANCE, GROUP_REQUESTER])
        travel_request = make_request(member, RequestState.SUBMITTED_FOR_PAYMENT)
        self.client.force_login(member)
        with mock.patch.object(TravelRequest, 'advance_covers_costs', return_value=True):
            self.client.post(reverse('request_settle', args=[travel_request.pk]), {'action': 'close'})
        travel_request.refresh_from_db()
        self.assertEqual(travel_request.state, RequestState.SUBMITTED_FOR_PAYMENT)

    def test_finance_cannot_pay_their_own_request(self):
        from payments.services import PaymentService
        member = make_user('payer', [GROUP_FINANCE, GROUP_REQUESTER])
        travel_request = make_request(member, RequestState.SUBMITTED_FOR_PAYMENT)
        with self.assertRaisesMessage(ValueError, 'You cannot pay your own request'):
            PaymentService().process_payment(travel_request.pk, 'manual', member)


class CsvSourceCurrencyTests(TestCase):

    def test_the_batch_file_uses_the_configured_source_currency(self):
        from payments.base import PaymentRequest
        from payments.gateways.wise import WiseCsvGateway
        request = PaymentRequest(amount=Decimal('10'), currency='GBP', recipient_name='A',
                                 recipient_email='a@example.org', reference='TSP1', metadata={})
        with self.settings(WISE_SOURCE_CURRENCY='GBP'):
            content = WiseCsvGateway().export_batch([request]).content
        self.assertIn('TSP1,PERSON,GBP,10,GBP,GBP', content)
