from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from payments.models import PaymentRecord
from payments.services import PaymentService
from profile.audit_log import AuditLogEntry
from profile.groups import GROUP_FINANCE
from tsp.models import RequestState
from tsp.test_advances import add_documents, make_request
from tsp.tests import make_requester, make_user


class BatchExportTests(TestCase):
    """A request in a batch file can be marked paid, or put back if the file was never used."""

    def setUp(self):
        self.finance = make_user('exportfinance', [GROUP_FINANCE])
        self.owner = make_requester('exportowner')
        self.request = make_request(self.owner, RequestState.SUBMITTED_FOR_PAYMENT, actual='400')
        self.service = PaymentService()
        self.client.force_login(self.finance)

    def undo(self):
        return self.client.post(reverse('payments:undo_export'), {
            'object_id': self.request.pk, 'gateway_id': 'wise-csv'}, follow=True)

    def test_putting_it_back_lets_it_be_paid_again(self):
        self.service.export_batch('wise-csv', self.finance)
        self.assertContains(self.client.get(reverse('payments:dashboard')), 'File not used')
        self.assertContains(self.undo(), 'is back in the queue')
        self.assertTrue(AuditLogEntry.objects.filter(action='payment.export_undone').exists())
        self.service.process_payment(self.request.pk, 'manual', self.finance)
        self.request.refresh_from_db()
        self.assertEqual(self.request.state, RequestState.PAID)

    def test_one_already_marked_paid_cannot_be_put_back(self):
        self.service.export_batch('wise-csv', self.finance)
        self.service.process_payment(self.request.pk, 'wise-csv', self.finance)
        self.assertContains(self.undo(), 'not waiting in a batch file')
        record = PaymentRecord.objects.get()
        self.assertEqual((record.status, record.metadata['batch_file']), ('completed', 'Send-by-email.csv'))

    def test_only_finance_can_put_one_back(self):
        self.service.export_batch('wise-csv', self.finance)
        self.client.force_login(self.owner)
        self.assertEqual(self.undo().status_code, 403)
        self.assertEqual(PaymentRecord.objects.get().status, 'exported')

    def test_an_exported_advance_can_be_marked_paid_and_the_claim_submitted(self):
        advance = make_request(self.owner, RequestState.ACCEPTED, actual='500')
        advance.advance_amount, advance.advance_currency = Decimal('300'), 'EUR'
        advance.advance_requested_at = timezone.now()
        advance.early_claim_allowed = True
        advance.save()
        self.service.export_batch('wise-csv', self.finance)
        self.service.process_payment(advance.pk, 'wise-csv', self.finance)
        self.assertFalse(self.service.get_queue().filter(pk=advance.pk).exists())
        add_documents(advance)
        self.client.force_login(self.owner)
        self.client.post(reverse('request_submit_for_payment', args=[advance.pk]))
        advance.refresh_from_db()
        self.assertEqual(advance.state, RequestState.SUBMITTED_FOR_PAYMENT)
