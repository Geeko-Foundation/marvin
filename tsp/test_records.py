import csv
import io
import tempfile
import zipfile

from django.core.files.base import ContentFile
from django.core.management import call_command
from django.db.models import ProtectedError
from django.test import TestCase
from django.urls import reverse

from payments.models import PaymentRecord
from profile.groups import GROUP_FINANCE, GROUP_REQUESTER, GROUP_TSP
from tsp.models import Document, RequestState, TravelRequest
from tsp.test_advances import make_request
from tsp.tests import make_event, make_requester, make_user


class ArchiveTests(TestCase):
    def test_clearing_an_event_removes_what_receipts_say_once_the_archive_has_it(self):
        travel_request = make_request(make_requester('archived'), RequestState.PAID)
        says = 'Merchant: "Bahn", Berlin\nCurrency: EUR\nTotal: 12.50'
        receipt = Document(request=travel_request, kind='receipt', original_name='r.pdf', mimetype='application/pdf',
                           size=8, uploaded_by=travel_request.user, label_values=says)
        receipt.file.save('r.pdf', ContentFile(b'%PDF-1.4'))
        with tempfile.TemporaryDirectory() as folder:
            def archive(**options):
                call_command('archive_event', travel_request.event_id, output=folder, force=True, stdout=io.StringIO(), **options)
                receipt.refresh_from_db()
                with zipfile.ZipFile(f'{folder}/event-{travel_request.event_id}-documents.zip') as archived:
                    (row,) = csv.DictReader(io.StringIO(archived.read('manifest.csv').decode()))
                return row['receipt_values'], receipt.label_values

            self.assertEqual(archive(), (says, says))
            self.assertEqual(archive(delete_files=True), (says, ''))
        self.assertFalse(receipt.file.storage.exists(receipt.file.name))


class UserSearchTests(TestCase):
    def test_staff_search_does_not_show_password_hashes(self):
        staff = make_user('searchstaff', [GROUP_TSP])
        staff.is_staff = True
        staff.save()
        make_user('searchtarget', [GROUP_REQUESTER])
        self.client.force_login(staff)
        page = self.client.get(reverse('search'), {'q': 'searchtarget'})
        self.assertContains(page, 'searchtarget')
        self.assertNotContains(page, 'pbkdf2_')
        self.assertNotContains(page, 'Password')


class AuditLogPageTests(TestCase):
    """Committee and finance can read the trail; requesters cannot."""

    def setUp(self):
        from profile.audit_log import record
        self.finance = make_user('auditfinance', [GROUP_FINANCE])
        self.req = TravelRequest.objects.create(
            user=make_requester('audited'), event=make_event(), description='T')
        record('payment.processed', user=self.finance,
               target=f'wise-api {self.req.reference}', detail='10.00 EUR')
        record('event.updated', user=self.finance, target='Asia Summit', detail='budget')

    def test_staff_see_entries_and_can_search_them(self):
        self.client.force_login(self.finance)
        html = self.client.get(reverse('audit_log')).content.decode()
        self.assertIn(f'wise-api <a href="/requests/{self.req.pk}/" class="link link-primary">'
                      f'{self.req.reference}</a>', html)
        self.assertIn('Asia Summit', html)
        html = self.client.get(reverse('audit_log'), {'q': self.req.reference}).content.decode()
        self.assertIn(f'>{self.req.reference}</a>', html)
        self.assertNotIn('Asia Summit', html)

    def test_requesters_are_refused(self):
        self.client.force_login(make_user('auditrequester', [GROUP_REQUESTER]))
        self.assertEqual(self.client.get(reverse('audit_log')).status_code, 403)

    def test_a_failed_write_does_not_break_the_callers_transaction(self):
        from django.db import transaction

        from profile.audit_log import record
        with transaction.atomic():
            # No action breaks the not-null rule, a real database error.
            self.assertIsNone(record(None, user=self.finance))
            # Still usable afterwards: on Postgres this fails without the savepoint.
            make_user('afterfailedaudit', [GROUP_REQUESTER])


class HistoryProtectionTests(TestCase):
    """Nothing in the admin can rewrite or remove what was paid."""

    def setUp(self):
        from django.contrib.contenttypes.models import ContentType
        self.admin = make_user('historyadmin', [])
        self.admin.is_staff = self.admin.is_superuser = True
        self.admin.save()
        self.event = make_event()
        self.req = TravelRequest.objects.create(user=make_user('historyowner', [GROUP_REQUESTER]),
                                                event=self.event, state=RequestState.PAID, description='T')
        self.record = PaymentRecord.objects.create(
            content_type=ContentType.objects.get_for_model(self.req), object_id=self.req.pk, gateway_id='manual',
            amount=10, currency='EUR', status='completed', reference=self.req.reference,
            recipient_name='x', recipient_email='x@example.org')
        self.client.force_login(self.admin)

    def test_payment_records_can_be_read_but_not_changed_or_deleted(self):
        change = reverse('admin:payments_paymentrecord_change', args=[self.record.pk])
        self.assertEqual(self.client.get(change).status_code, 200)
        self.client.post(change, {'status': 'failed'})
        self.client.post(reverse('admin:payments_paymentrecord_delete', args=[self.record.pk]), {'post': 'yes'})
        self.record.refresh_from_db()
        self.assertEqual(self.record.status, 'completed')

    def test_a_paid_request_cannot_be_deleted_in_the_admin(self):
        self.client.post(reverse('admin:tsp_travelrequest_delete', args=[self.req.pk]), {'post': 'yes'})
        self.assertTrue(PaymentRecord.objects.filter(pk=self.record.pk).exists())
        response = self.client.get(reverse('admin:tsp_travelrequest_changelist'))
        self.assertNotContains(response, 'delete_selected')

    def test_an_event_with_requests_cannot_be_deleted_at_all(self):
        from django.db.models import ProtectedError
        with self.assertRaises(ProtectedError):
            self.event.delete()
        self.assertTrue(PaymentRecord.objects.filter(pk=self.record.pk).exists())


class RecordKeepingTests(TestCase):

    def test_someone_with_requests_cannot_be_deleted(self):
        owner = make_user('owner', [GROUP_REQUESTER])
        make_request(owner, RequestState.PAID)
        with self.assertRaises(ProtectedError):
            owner.delete()
