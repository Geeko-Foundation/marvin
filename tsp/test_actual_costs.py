from datetime import date
from decimal import Decimal

from django.core.files.base import ContentFile
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from profile.audit_log import AuditLogEntry
from tsp.models import Document, Expense, RequestState
from tsp.services import agreement, receipts
from tsp.test_advances import make_request
from tsp.test_receipts import ReceiptCase, png
from tsp.tests import claim_form, make_requester


class CostsAndReceiptsTests(TestCase):
    """One page for what each approved line cost and the receipts behind it."""

    def setUp(self):
        self.owner = make_requester('costsowner')
        self.request = make_request(self.owner, RequestState.ACCEPTED)
        self.expense = self.request.expenses.get()
        self.url = reverse('request_actuals', args=[self.request.pk])
        self.client.force_login(self.owner)

    def save(self, *rows, costs=(), **extra):
        return self.client.post(self.url, claim_form(*rows, costs=costs) | extra)

    def saved(self, name='r.pdf', values='Currency: EUR\nTotal: 12.50', travel_request=None, kind='receipt'):
        travel_request = travel_request or self.request
        return Document.objects.create(
            request=travel_request, kind=kind, file=ContentFile(b'%PDF-1.4', name=name), original_name=name,
            mimetype='application/pdf', size=8, uploaded_by=travel_request.user, label_values=values)

    def errors(self, response):
        return [set(errors) for errors in response.context['receipt_forms'].errors]

    def test_each_box_has_a_label(self):
        page = self.client.get(self.url)
        self.assertContains(page, 'for="id_expenses-0-actual_amount"')
        self.assertContains(page, 'for="id_expenses-0-actual_currency"')

    def test_costs_and_receipts_are_saved_together(self):
        self.save({'expense': self.expense.pk, 'merchant': 'Deutsche  Bahn', 'issued': '2027-06-14', 'total': '80.5',
                   'currency': 'eur'}, costs=[(self.expense, '80.50')])
        self.expense.refresh_from_db()
        document = self.request.documents.get()
        self.assertEqual(self.expense.actual_amount, Decimal('80.50'))
        self.assertEqual((document.expense, document.kind, document.original_name, document.uploaded_by),
                         (self.expense, 'receipt', 'r.pdf', self.owner))
        self.assertEqual(document.label_values, 'Merchant: Deutsche Bahn\nDate: 2027-06-14\nCurrency: EUR\nTotal: 80.5')

    def test_a_total_typed_as_a_power_of_ten_is_stored_as_a_plain_number(self):
        self.save({'total': '1e2'})
        self.assertEqual(self.request.documents.get().label_values, 'Currency: EUR\nTotal: 100')
        self.assertEqual(receipts.incomplete(self.request), [])

    def test_a_receipt_can_be_saved_before_the_costs_are_known(self):
        self.save({}, costs=[(self.expense, '')])
        self.assertEqual(self.request.documents.count(), 1)
        self.assertFalse(self.request.has_all_actual_amounts())

    def test_one_mistake_saves_nothing(self):
        kept = self.saved()
        for row, wrong in (({'total': '1,234'}, 'total'), ({'total': ''}, 'total'), ({'currency': 'EURO'}, 'currency'),
                           ({'currency': '€'}, 'currency'), ({'currency': ''}, 'currency'), ({'issued': '31.6.2027'}, 'issued'),
                           ({'merchant': '<b>Bahn</b>'}, 'merchant'), ({'file': ''}, 'file')):
            with self.subTest(row=row):
                page = self.save({'id': kept.pk, 'total': '99'}, {}, row, costs=[(self.expense, '80')])
                self.assertEqual(self.errors(page), [set(), set(), {wrong}])
                self.assertContains(page, 'Nothing is saved yet')
                self.expense.refresh_from_db()
                self.assertIsNone(self.expense.actual_amount)
                self.assertEqual(self.request.documents.get().label_values, 'Currency: EUR\nTotal: 12.50')

    def test_a_long_file_name_is_kept(self):
        name = f'{"booking confirmation " * 8}.pdf'
        self.save({'file': ContentFile(b'%PDF-1.4', name=name)})
        self.assertEqual(self.request.documents.get().original_name, name)

    def test_a_row_taken_out_before_sending_is_not_missed(self):
        data = claim_form({}, {}, {})
        self.client.post(self.url, {name: value for name, value in data.items() if not name.startswith('documents-1-')})
        self.assertEqual(self.request.documents.count(), 2)

    def test_a_receipt_only_backs_an_approved_line_of_its_own_request(self):
        other = make_request(make_requester('other'), RequestState.ACCEPTED).expenses.get()
        unapproved = Expense.objects.create(request=self.request, category='meals', description='Dinner', estimated_amount=20)
        for expense in (other, unapproved):
            self.assertEqual(self.errors(self.save({'expense': expense.pk})), [{'expense'}])
        self.assertFalse(self.request.documents.exists())

    def test_another_requests_receipt_cannot_be_changed_or_removed_from_here(self):
        theirs = self.saved(travel_request=make_request(make_requester('other'), RequestState.ACCEPTED))
        for row in ({'total': '99'}, {'DELETE': 'on'}):
            self.save({'id': theirs.pk, 'file': ContentFile(b'%PDF-1.4', name='r.pdf')} | row)
            theirs.refresh_from_db()
            self.assertEqual(theirs.label_values, 'Currency: EUR\nTotal: 12.50')
            self.assertFalse(self.request.documents.exists())

    def test_what_a_receipt_says_can_be_corrected_later_and_its_other_labels_stay(self):
        document = self.saved(values='total: 12\nVat number: DE1')
        page = self.client.get(self.url)
        self.assertEqual(page.context['receipt_forms'][0]['total'].value(), Decimal('12'))
        self.save({'id': document.pk, 'total': '13.00', 'currency': 'CZK', 'issued': '2027-06-15'})
        document.refresh_from_db()
        self.assertEqual(document.label_values, 'Date: 2027-06-15\nCurrency: CZK\nTotal: 13.00\nVat number: DE1')
        page = self.client.get(self.url)
        self.assertEqual(page.context['receipt_forms'][0]['issued'].value(), date(2027, 6, 15))

    def test_a_removed_receipt_goes_with_its_file(self):
        document = self.saved()
        storage, name = document.file.storage, document.file.name
        # Its other boxes are switched off once it is marked, so they are not sent.
        self.client.post(self.url, claim_form() | {
            'documents-TOTAL_FORMS': 1, 'documents-INITIAL_FORMS': 1, 'documents-0-id': document.pk, 'documents-0-DELETE': 'on'})
        self.assertFalse(self.request.documents.exists())
        self.assertFalse(storage.exists(name))
        entry = AuditLogEntry.objects.get(action='document.removed')
        self.assertEqual((entry.user, entry.detail), (self.owner, 'r.pdf'))

    def test_the_request_page_says_what_is_still_missing(self):
        def page():
            return self.client.get(reverse('request_detail', args=[self.request.pk]))
        sign = reverse('agreement_sign', args=[self.request.pk])
        self.assertContains(page(), 'Report what each approved expense actually cost first')
        self.save({'file': ContentFile(b'%PDF-1.4', name='train.pdf')}, costs=[(self.expense, '12.50')])
        self.assertContains(page(), 'You sign here once your receipt and invoice are uploaded')
        old = self.saved('old.pdf', values='', kind='invoice')
        self.assertContains(page(), 'Fill in the total and currency of old.pdf first')
        self.assertNotContains(page(), sign)
        self.assertRedirects(self.client.get(sign), reverse('request_detail', args=[self.request.pk]))
        old.label_values = 'Currency: EUR\nTotal: 12.50'
        old.save()
        self.assertContains(page(), sign)


class PairWritingTests(SimpleTestCase):
    def test_what_is_written_reads_back_and_a_value_cannot_add_a_line(self):
        text = receipts.format_pairs({'Merchant': 'A\nTotal: 1', 'Date': None, 'Total': Decimal('0')})
        self.assertEqual(receipts.parse_pairs(text), ({'Merchant': 'A Total: 1', 'Total': '0'}, []))


class BeforeSigningTests(ReceiptCase):
    """What the requester is told to look at. The hotel's actual cost is 180.00 EUR."""

    def add(self, total, currency='EUR', kind='receipt', **fields):
        return self.upload(f'{kind}.png', png(300, 600, dpi=300), kind=kind, values=f'Total: {total}\nCurrency: {currency}',
                           **{'expense': self.expense} | fields)

    def test_receipts_that_add_up_need_no_look(self):
        for rows in ([('180.00',)], [('100',), ('80',)], [('180', 'EUR', 'receipt'), ('180', 'EUR', 'invoice')],
                     [('100', 'EUR', 'receipt'), ('80', 'EUR', 'invoice')],
                     [('180',), ('999', 'CZK')], [('4500', 'CZK')]):
            with self.subTest(rows=rows):
                self.tr.documents.all().delete()
                for row in rows:
                    self.add(*row)
                self.assertEqual(receipts.to_check(self.tr), [])

    def test_a_difference_is_a_warning_with_each_kind_on_its_own(self):
        self.add('150')
        self.add('150', kind='invoice')
        self.add('999', 'CZK')
        self.add('30', expense=None)
        self.assertEqual(receipts.to_check(self.tr), [
            'Hotel: the actual cost is 180.00 EUR, but there is 150.00 EUR in receipts and 150.00 EUR in invoices.'])

    def test_files_are_named_and_a_photo_of_unknown_size_is_not_reported(self):
        self.upload('phone.png', png(4000, 3000))
        self.upload('poster.png', png(9000, 3000, dpi=100), values='Total: 5\nCurrency: EUR')
        self.upload('broken.pdf', b'%PDF-nonsense', values='Total: 5\nCurrency: EUR')
        lines = receipts.to_check(self.tr)
        self.assertEqual([line.split(':')[0] for line in lines], ['broken.pdf', 'poster.png', 'phone.png'])
        self.assertIn('phone.png: currency is missing, total is missing.', lines)

    def test_the_category_is_the_cost_lines_unless_the_receipt_says_otherwise(self):
        self.add('180')
        self.upload('own.png', png(300, 600, dpi=300), expense=self.expense, values='category: Meals')
        self.upload('loose.png', png(300, 600, dpi=300))
        rows = receipts.load(self.tr)[1].rows
        self.assertEqual([row.get('Category') for row in rows], [self.expense.get_category_display(), 'Meals', None])
        self.assertNotIn('category', rows[1])

    def test_the_agreement_lists_what_was_entered(self):
        self.client.force_login(self.user)
        self.client.post(reverse('request_actuals', args=[self.tr.pk]), claim_form(
            {'file': ContentFile(png(300, 600, dpi=300), name='h.png'), 'expense': self.expense.pk, 'merchant': 'Hotel Adler',
             'issued': '2099-05-02', 'total': '180.00'}, costs=[(self.expense, '180.00')]))
        _, report = agreement.render_with_report(self.tr)
        document = self.tr.documents.get()
        self.assertEqual(report.csv.decode().splitlines()[1].split(','), [
            receipts.receipt_id(document), 'receipt', 'h.png', '2', 'EUR', '180.00', self.expense.get_category_display(),
            'Hotel Adler', '2099-05-02', ''])
