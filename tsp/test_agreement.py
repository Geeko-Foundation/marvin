import html
import io
import re
from datetime import date
from decimal import Decimal

import markdown
from django.contrib.auth.models import User
from django.core.checks import run_checks
from django.db import connection
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase, override_settings, skipUnlessDBFeature
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django_otp.oath import totp
from django_otp.plugins.otp_totp.models import TOTPDevice
from pypdf import PdfReader

from marvin.branding import branding
from payments.models import PaymentRecord
from profile.audit_log import AuditLogEntry
from tsp.models import AgreementSignature, Document, DocumentKind, Event, Expense, RequestState, TravelRequest
from tsp.services import agreement
from tsp.tests import claim_form, make_requester

KEY, CERT = agreement.make_self_signed('Test Org', days=30)


def code(device):
    return str(totp(device.bin_key, device.step, device.t0, device.digits, device.drift)).zfill(device.digits)


@override_settings(AGREEMENT_SIGNING_KEY=KEY, AGREEMENT_SIGNING_CERT=CERT, TERMS_VERSION='1.0')
class AgreementTests(TestCase):
    def setUp(self):
        self.user = make_requester('signer')
        self.user.first_name, self.user.last_name = 'Zoë', 'Ünal'
        self.user.save()
        event = Event.objects.create(name='Conf', location='Berlin', start_date=date(2099, 5, 1), end_date=date(2099, 5, 3))
        self.tr = TravelRequest.objects.create(user=self.user, event=event, state=RequestState.ACCEPTED, description='Trip')
        self.expense = Expense.objects.create(
            request=self.tr, category='flight', description='Flight', estimated_amount=600, estimated_currency='EUR',
            approved_amount=600, approved_currency='EUR', actual_amount=Decimal('412.50'), actual_currency='EUR')
        self.device = TOTPDevice.objects.create(user=self.user, name='Authenticator app', confirmed=True)
        self.client.force_login(self.user)
        self.url = reverse('agreement_sign', args=[self.tr.pk])

    def sign(self, **overrides):
        shown = agreement.digest(agreement.render(self.tr))
        data = {'shown_sha256': shown, 'agree': 'on', 'token': code(self.device)}
        data.update(overrides)
        return self.client.post(self.url, data)

    # --- the document -----------------------------------------------------------------

    def test_the_same_request_gives_the_same_bytes_so_the_hash_means_something(self):
        self.assertEqual(agreement.render(self.tr), agreement.render(self.tr))

    def test_the_preview_is_a_pdf_only_the_requester_can_open(self):
        url = reverse('agreement_preview', args=[self.tr.pk])
        response = self.client.get(url)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertTrue(response.content.startswith(b'%PDF-'))
        make_requester('other')
        self.client.login(username='other', password='x')
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_the_name_is_set_in_the_signature_font_at_twelve_points(self):
        style = agreement._styles()['signature']
        self.assertEqual((style.fontName, style.fontSize), ('CedarvilleCursive', 12))

    def test_a_name_the_signature_font_cannot_draw_falls_back_rather_than_going_blank(self):
        self.assertEqual(agreement.signature_font('Zoë Ünal'), 'CedarvilleCursive')
        self.assertEqual(agreement.signature_font('Иванова'), 'NotoSans-Italic')

    def test_greek_and_cyrillic_names_print_with_the_embedded_font(self):
        User.objects.filter(pk=self.user.pk).update(first_name='Σοφία', last_name='Иванова')
        self.tr.user.refresh_from_db()
        pdf = agreement.render(self.tr)
        self.assertIn(b'NotoSans', pdf)

    def test_the_signed_by_line_is_drawn_on_every_page(self):
        from unittest import mock

        from pyhanko.pdf_utils.reader import PdfFileReader

        for i in range(60):  # enough lines to run onto more pages
            Expense.objects.create(
                request=self.tr, category='hotel', description=f'Night {i}', estimated_amount=50, estimated_currency='EUR',
                approved_amount=50, approved_currency='EUR', actual_amount=50, actual_currency='EUR')
        signing = agreement.Signing('Zoë Ünal', 'a@b.c', timezone.now(), '1.2.3.4', 'x' * 64)
        with mock.patch.object(agreement, '_draw_footer', wraps=agreement._draw_footer) as footer:
            pdf = agreement.render(self.tr, signing)
        pages = int(PdfFileReader(io.BytesIO(pdf)).root['/Pages']['/Count'])
        self.assertGreater(pages, 2)
        self.assertEqual(footer.call_count, pages)
        # The preview they sign is not signed yet, so it carries no such line.
        with mock.patch.object(agreement, '_draw_footer') as none:
            agreement.render(self.tr)
        self.assertEqual(none.call_count, 0)

    def test_the_signed_pdf_embeds_that_font(self):
        self.sign()
        self.assertIn(b'Cedarville', Document.objects.get(request=self.tr).file.read())

    # --- signing ----------------------------------------------------------------------

    def test_a_right_code_files_a_sealed_signed_form_with_its_record(self):
        response = self.sign()
        self.assertRedirects(response, reverse('request_detail', args=[self.tr.pk]) + '#documents',
                             fetch_redirect_response=False)
        document = Document.objects.get(request=self.tr, kind=DocumentKind.SIGNED_FORM)
        pdf = document.file.read()
        self.assertTrue(pdf.startswith(b'%PDF-'))
        self.assertIn(b'/ByteRange', pdf)  # sealed
        signature = AgreementSignature.objects.get(document=document)
        self.assertEqual(signature.user, self.user)
        self.assertEqual(signature.terms_version, '1.0')
        self.assertEqual(signature.content_sha256, agreement.digest(agreement.render(self.tr)))
        self.assertTrue(AuditLogEntry.objects.filter(action='agreement.signed').exists())
        self.assertTrue(self.tr.has_all_required_documents() or self.tr.missing_document_kinds() == ['Receipt', 'Invoice'])

    def test_the_seal_breaks_if_the_file_is_changed(self):
        from pyhanko.keys import load_certs_from_pemder_data
        from pyhanko.pdf_utils.reader import PdfFileReader
        from pyhanko.sign.validation import validate_pdf_signature
        from pyhanko_certvalidator import ValidationContext

        self.sign()
        pdf = Document.objects.get(request=self.tr).file.read()
        context = ValidationContext(trust_roots=list(load_certs_from_pemder_data(CERT.encode())))

        def intact(data):
            reader = PdfFileReader(io.BytesIO(data))
            return validate_pdf_signature(reader.embedded_signatures[0], context).intact

        self.assertTrue(intact(pdf))
        # The text is compressed, so change a byte the seal covers that is not.
        self.assertFalse(intact(pdf.replace(b'ReportLab', b'ReportLaB', 1)))

    def page_one(self):
        return PdfReader(io.BytesIO(agreement.render(self.tr))).pages[0].extract_text()

    def test_page_one_says_what_was_approved_spent_and_will_be_paid(self):
        over = Expense.objects.create(
            request=self.tr, category='lodging', description='Hotel', estimated_amount=300, estimated_currency='EUR',
            approved_amount=300, approved_currency='EUR', actual_amount=Decimal('342.00'), actual_currency='EUR')
        text = ' '.join(self.page_one().split())
        self.assertIn('600.00 EUR 412.50 EUR 412.50 EUR', text)
        self.assertIn('300.00 EUR 342.00 EUR 300.00 EUR', text)  # never more than was approved
        self.assertIn('Total 900.00 EUR 754.50 EUR 712.50 EUR', text)
        self.assertNotIn('Advance', text)
        PaymentRecord.objects.create(content_object=self.tr, gateway_id='manual', amount=200, currency='EUR', purpose='advance',
                                     recipient_name='x', recipient_email='x@example.org', reference='T', status='completed')
        self.assertIn('Advance already paid 200.00 EUR Left to be paid 512.50 EUR', ' '.join(self.page_one().split()))
        PaymentRecord.objects.update(amount=800)
        self.assertIn('To be paid back 87.50 EUR', ' '.join(self.page_one().split()))
        over.actual_amount = None
        over.save()
        self.assertIn('Total 900.00 EUR 412.50 EUR -', ' '.join(self.page_one().split()))
        # No rate was fixed for this currency, so nothing is promised until finance has looked at it.
        over.actual_amount, over.actual_currency = 8000, 'CZK'
        over.save()
        text = ' '.join(self.page_one().split())
        self.assertIn('300.00 EUR 8,000.00 CZK finance to settle', text)
        self.assertIn('Total 900.00 EUR 8,000.00 CZK 412.50 EUR - Advance already paid 800.00 EUR', text)
        self.assertNotIn('back', text)

    def test_every_word_of_the_terms_and_the_privacy_policy_is_in_the_document(self):
        """The statement says they are appended, so nothing may get lost, such as a new kind of list."""
        def squeeze(text):
            return re.sub(r'[\s•]', '', text)
        document = squeeze(''.join(p.extract_text() for p in PdfReader(io.BytesIO(agreement.render(self.tr))).pages))
        for name in ('terms', 'privacy'):
            source = markdown.markdown(render_to_string(f'legal/{name}.md', branding(None)), extensions=['tables'])
            for part in re.split(r'</?(?:h\d|p|li|td|th)>', source):
                with self.subTest(name, part=part):
                    self.assertIn(squeeze(html.unescape(re.sub(r'<[^>]+>', '', part))), document)

    def test_a_wrong_code_signs_nothing(self):
        response = self.sign(token='000000')
        page = response.content.decode()
        self.assertLess(page.index('That code did not work'), page.index('<iframe'))  # where it is seen
        self.assertContains(response, 'did not work', status_code=400)
        self.assertFalse(Document.objects.filter(kind=DocumentKind.SIGNED_FORM).exists())

    def test_the_box_must_be_ticked(self):
        self.assertContains(self.sign(agree=''), 'Tick the box', status_code=400)
        self.assertFalse(AgreementSignature.objects.exists())

    def test_it_refuses_if_what_they_were_shown_is_not_what_is_now_on_file(self):
        self.assertContains(self.sign(shown_sha256='0' * 64), 'changed while you were reading', status_code=400)
        self.assertFalse(AgreementSignature.objects.exists())

    def test_without_an_authenticator_there_is_nothing_to_sign_with(self):
        self.device.delete()
        self.assertContains(self.client.get(self.url), 'Set one up')
        self.assertFalse(AgreementSignature.objects.exists())

    @override_settings(AGREEMENT_SIGNING_KEY='', AGREEMENT_SIGNING_CERT='')
    def test_without_a_certificate_it_says_so_and_files_nothing(self):
        self.assertContains(self.sign(), 'not set up on this server', status_code=400)
        self.assertFalse(Document.objects.filter(kind=DocumentKind.SIGNED_FORM).exists())

    def test_only_the_requester_signs_and_only_while_accepted(self):
        make_requester('other')
        self.client.login(username='other', password='x')
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.login(username='signer', password='x')
        TravelRequest.objects.filter(pk=self.tr.pk).update(state=RequestState.SUBMITTED_FOR_PAYMENT)
        self.assertRedirects(self.client.get(self.url), reverse('request_detail', args=[self.tr.pk]),
                             fetch_redirect_response=False)

    def test_actual_costs_must_be_in_first(self):
        Expense.objects.filter(pk=self.expense.pk).update(actual_amount=None)
        self.assertRedirects(self.client.get(self.url), reverse('request_detail', args=[self.tr.pk]),
                             fetch_redirect_response=False)

    # --- when the costs change --------------------------------------------------------

    def test_changing_the_costs_voids_the_signature(self):
        self.sign()
        self.assertEqual(agreement.void(self.tr), 1)
        self.assertFalse(Document.objects.filter(kind=DocumentKind.SIGNED_FORM).exists())
        self.assertFalse(AgreementSignature.objects.exists())

    def save(self, *receipts, amount='412.50'):
        return self.client.post(reverse('request_actuals', args=[self.tr.pk]),
                                claim_form(*receipts, costs=[(self.expense, amount)]), follow=True)

    def test_saving_new_actual_costs_voids_it(self):
        self.sign()
        self.save(amount='300')
        self.expense.refresh_from_db()
        self.assertEqual(self.expense.actual_amount, Decimal('300'))
        self.assertFalse(AgreementSignature.objects.exists())
        self.assertFalse(Document.objects.filter(kind=DocumentKind.SIGNED_FORM).exists())

    def test_changing_a_receipt_voids_it_and_saving_the_same_again_does_not(self):
        values = {'merchant': 'Hotel Adler', 'issued': '2099-05-02', 'expense': self.expense.pk}
        self.save(values)
        saved = {'id': self.tr.documents.get().pk, **values}
        self.sign()
        self.save(saved)
        self.assertTrue(AgreementSignature.objects.exists())
        self.save(saved | {'total': '13'})
        self.assertFalse(AgreementSignature.objects.exists())

    def remove(self, kind):
        document = self.tr.documents.get(kind=kind)
        return self.client.post(reverse('request_document_delete', args=[self.tr.pk, document.pk]), follow=True)

    def test_adding_a_receipt_voids_it(self):
        self.sign()
        self.assertContains(self.save({}), 'needs signing again')
        self.assertFalse(AgreementSignature.objects.exists())
        self.assertFalse(Document.objects.filter(kind=DocumentKind.SIGNED_FORM).exists())

    def test_removing_a_receipt_voids_it_but_removing_the_csv_copy_does_not(self):
        self.save({})
        self.sign()
        self.assertNotContains(self.remove(DocumentKind.RECEIPT_DATA), 'needs signing again')
        self.assertTrue(AgreementSignature.objects.exists())
        self.assertContains(self.remove(DocumentKind.RECEIPT), 'needs signing again')
        self.assertFalse(AgreementSignature.objects.exists())

    @skipUnlessDBFeature('has_select_for_update')
    def test_costs_and_documents_wait_for_a_claim_that_is_being_submitted(self):
        table = TravelRequest._meta.db_table
        for view, args in (('request_actuals', []), ('request_document_delete', [0])):
            with self.subTest(view=view):
                with CaptureQueriesContext(connection) as queries:
                    self.client.post(reverse(view, args=[self.tr.pk, *args]))
                self.assertTrue(any('FOR UPDATE' in q['sql'] and f'FROM "{table}"' in q['sql'] for q in queries))

    def test_changing_the_amounts_voids_it(self):
        self.sign()
        self.client.post(reverse('request_edit', args=[self.tr.pk]), {
            'event': self.tr.event_id, 'description': 'Trip',
            'expenses-TOTAL_FORMS': 1, 'expenses-INITIAL_FORMS': 1, 'expenses-0-id': self.expense.pk,
            'expenses-0-category': 'flight', 'expenses-0-description': 'Flight',
            'expenses-0-estimated_amount': '700', 'expenses-0-estimated_currency': 'EUR'})
        self.tr.refresh_from_db()
        self.assertEqual(self.tr.state, RequestState.SUBMITTED)
        self.assertFalse(AgreementSignature.objects.exists())
        self.assertFalse(Document.objects.filter(kind=DocumentKind.SIGNED_FORM).exists())

    def test_a_signature_for_other_figures_stops_the_submit(self):
        self.sign()
        Expense.objects.filter(pk=self.expense.pk).update(actual_amount=Decimal('1.00'))
        response = self.client.post(reverse('request_submit_for_payment', args=[self.tr.pk]))
        self.assertRedirects(response, reverse('request_detail', args=[self.tr.pk]), fetch_redirect_response=False)
        self.assertFalse(AgreementSignature.objects.exists())

    def test_signing_attaches_receipts_csv_and_files_a_separate_copy_that_a_void_removes(self):
        from django.core.files.base import ContentFile
        data = b'%PDF-1.4\n'  # unreadable on purpose: it is still a row, flagged
        Document.objects.create(
            request=self.tr, kind=DocumentKind.RECEIPT, file=ContentFile(data, name='r.pdf'), original_name='r.pdf',
            mimetype='application/pdf', size=len(data), uploaded_by=self.user, label_values='Total: 9.99\nCurrency: EUR')
        self.sign()
        signed = Document.objects.get(request=self.tr, kind=DocumentKind.SIGNED_FORM)
        embedded = PdfReader(io.BytesIO(signed.file.read())).attachments['receipts.csv'][0]
        copy = Document.objects.get(request=self.tr, kind=DocumentKind.RECEIPT_DATA)
        self.assertEqual(copy.file.read(), embedded)
        self.assertIn(b'9.99', embedded)
        self.assertEqual(agreement.void(self.tr), 1)
        self.assertFalse(Document.objects.filter(kind=DocumentKind.RECEIPT_DATA).exists())


class SigningKeyCheckTests(SimpleTestCase):
    """Without the key nobody can submit a claim, so a deploy has to stop before it reaches people."""

    def stopped(self, key, cert):
        with override_settings(AGREEMENT_SIGNING_KEY=key, AGREEMENT_SIGNING_CERT=cert):
            return 'tsp.E001' in [message.id for message in run_checks(include_deployment_checks=True)]

    def test_a_deploy_stops_without_a_working_key(self):
        self.assertTrue(self.stopped('', ''))
        self.assertTrue(self.stopped(KEY, 'pasted wrongly'))
        self.assertFalse(self.stopped(KEY, CERT))

    @override_settings(AGREEMENT_SIGNING_KEY='', AGREEMENT_SIGNING_CERT='')
    def test_everyday_checks_do_not_ask_for_it(self):
        self.assertNotIn('tsp.E001', [message.id for message in run_checks()])
