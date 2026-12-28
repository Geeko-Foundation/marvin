import csv
import io
import shutil
import tempfile
from datetime import date
from decimal import Decimal
from unittest import mock

from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.utils import timezone
from PIL import Image
from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen import canvas as rl_canvas

from tsp.models import Document, DocumentKind, Event, Expense, RequestState, TravelRequest
from tsp.services import agreement, receipts
from tsp.tests import make_requester


def png(width, height, dpi=None, mode='RGB'):
    out = io.BytesIO()
    kwargs = {'dpi': (dpi, dpi)} if dpi else {}
    Image.new(mode, (width, height), 'white').save(out, 'PNG', **kwargs)
    return out.getvalue()


def pdf(*sizes):
    out = io.BytesIO()
    c = rl_canvas.Canvas(out)
    for number, (w, h) in enumerate(sizes, 1):
        c.setPageSize((w, h))
        c.drawString(20, 20, f'receipt page {number}')
        c.showPage()
    c.save()
    return out.getvalue()


@override_settings(TERMS_VERSION='1.0')
class ReceiptCase(TestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, True)
        override = override_settings(MEDIA_ROOT=self.media)
        override.enable()
        self.addCleanup(override.disable)
        self.user = make_requester('rec')
        event = Event.objects.create(name='Conf', location='Berlin', start_date=date(2099, 5, 1), end_date=date(2099, 5, 3))
        self.tr = TravelRequest.objects.create(user=self.user, event=event, state=RequestState.ACCEPTED, description='Trip')
        self.expense = Expense.objects.create(
            request=self.tr, category='hotel', description='Hotel', estimated_amount=200, estimated_currency='EUR',
            approved_amount=200, approved_currency='EUR', actual_amount=Decimal('180.00'), actual_currency='EUR')

    def upload(self, name, data, expense=None, kind=DocumentKind.RECEIPT, values=''):
        return Document.objects.create(
            request=self.tr, kind=kind, file=ContentFile(data, name=name), original_name=name,
            mimetype='x/y', size=len(data), uploaded_by=self.user, expense=expense, label_values=values)

    def laid_out(self):
        items, report = receipts.load(self.tr)
        receipts.layout(items, report)
        return items, report


class ReceiptLayoutTests(ReceiptCase):

    def test_real_size_is_kept_and_a_small_receipt_is_never_enlarged(self):
        self.upload('small.png', png(300, 600, dpi=300))  # 1 x 2 inches
        (item,), report = self.laid_out()
        self.assertEqual((round(item.width), round(item.height), item.scale), (72, 144, 1.0))
        self.assertEqual((report.skipped, report.guessed, report.shrunk), ([], [], []))

    def test_small_receipts_share_a_page_in_upload_order(self):
        for n in range(3):
            self.upload(f'r{n}.png', png(300, 600, dpi=300))
        items, _ = self.laid_out()
        self.assertEqual({i.sheet for i in items}, {0})
        self.assertEqual([i.name for i in sorted(items, key=lambda i: (i.y, i.x))], ['r0.png', 'r1.png', 'r2.png'])

    def test_a_receipt_too_big_for_the_page_is_shrunk_and_reported_when_heavily(self):
        self.upload('huge.pdf', pdf((3000, 4000)))
        (item,), report = self.laid_out()
        self.assertLess(item.scale, 0.5)
        self.assertEqual([name for name, _ in report.shrunk], ['huge.pdf'])

    def test_a_slightly_big_receipt_is_shrunk_but_not_reported(self):
        self.upload('a3.pdf', pdf((842, 1191)))
        (item,), report = self.laid_out()
        self.assertTrue(0.5 <= item.scale < 1)
        self.assertEqual(report.shrunk, [])

    def test_an_image_with_no_real_size_is_a_reported_guess(self):
        self.upload('photo.png', png(900, 600))
        (item,), report = self.laid_out()
        self.assertTrue(item.guessed)
        self.assertEqual(report.guessed, ['photo.png'])
        self.assertEqual(round(item.width), 432)  # 900 px at the assumed 150 dpi

    def test_every_page_of_a_multi_page_pdf_is_placed_and_only_the_first_shows_the_total(self):
        self.upload('trip.pdf', pdf((300, 400), (300, 400), (300, 400)), expense=self.expense, values='Total: 180\nCurrency: EUR')
        items, _ = self.laid_out()
        self.assertEqual(len(items), 3)
        self.assertIn('Hotel: 180.00 EUR', items[0].caption)
        self.assertIn('page 2 of 3', items[1].caption)
        self.assertNotIn('180.00', items[1].caption)

    def test_a_page_scanned_sideways_is_turned_upright(self):
        scan = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf((300, 400)))))
        scan.pages[0].rotate(90)
        out = io.BytesIO()
        scan.write(out)
        self.upload('sideways.pdf', out.getvalue())
        (item,), _ = self.laid_out()
        self.assertEqual((item.width, item.height), (400, 300))

    def test_the_amount_beneath_a_receipt_is_its_own_total_as_in_the_csv(self):
        self.upload('a.png', png(300, 300, dpi=300), expense=self.expense, values='Total: 100.50\nCurrency: EUR')
        self.upload('b.png', png(300, 300, dpi=300), expense=self.expense, values='Total: 79.50\nCurrency: EUR')
        self.upload('c.png', png(300, 300, dpi=300), values='Total: 12\nCurrency: CZK')
        self.upload('d.png', png(300, 300, dpi=300))
        items, report = self.laid_out()
        self.assertEqual([i.caption.split(' · ', 2)[2] for i in items], [
            'Hotel: 100.50 EUR', 'Hotel: 79.50 EUR', '12.00 CZK, cost not linked', 'no total, cost not linked'])
        self.assertEqual([row['Total'] for row in report.rows], ['100.50', '79.50', '12', ''])

    def test_files_that_cannot_be_read_are_skipped_and_reported(self):
        self.upload('broken.png', b'not an image')
        self.upload('broken.pdf', b'%PDF-1.4 nonsense')
        self.upload('good.png', png(300, 300, dpi=300))
        items, report = self.laid_out()
        self.assertEqual([i.name for i in items], ['good.png'])
        self.assertEqual(sorted(name for name, _ in report.skipped), ['broken.pdf', 'broken.png'])

    def test_a_file_missing_from_storage_is_skipped(self):
        document = self.upload('gone.png', png(300, 300, dpi=300))
        document.file.storage.delete(document.file.name)
        _, report = self.laid_out()
        self.assertEqual(report.skipped, [('gone.png', 'the file is missing from storage')])

    def test_only_receipts_and_invoices_are_included(self):
        self.upload('signed.pdf', pdf((300, 400)), kind=DocumentKind.SIGNED_FORM)
        self.upload('inv.png', png(300, 300, dpi=300), kind=DocumentKind.INVOICE)
        items, _ = self.laid_out()
        self.assertEqual([i.name for i in items], ['inv.png'])

    def test_the_uploaded_files_are_not_changed(self):
        pdf_bytes, png_bytes = pdf((300, 400)), png(300, 300, dpi=300)
        documents = [self.upload('a.pdf', pdf_bytes), self.upload('b.png', png_bytes)]
        agreement.render(self.tr)
        for document, original in zip(documents, (pdf_bytes, png_bytes)):
            with document.file.open('rb') as handle:
                self.assertEqual(handle.read(), original)

    def test_a_photo_is_shrunk_once_but_its_caption_follows_what_is_entered(self):
        document = self.upload('a.png', png(300, 300, dpi=300), expense=self.expense, values='Total: 180\nCurrency: EUR')
        with mock.patch('tsp.services.receipts._jpeg', wraps=receipts._jpeg) as shrink:
            self.assertEqual(agreement.render(self.tr), agreement.render(self.tr))
            self.assertIn('180.00 EUR', self.laid_out()[0][0].caption)
            document.label_values = 'Total: 99\nCurrency: EUR'
            document.save()
            self.assertIn('99.00 EUR', self.laid_out()[0][0].caption)
        self.assertEqual(shrink.call_count, 1)

    def test_the_agreement_includes_the_receipts_and_is_the_same_every_time(self):
        values = 'Total: 1\nCurrency: EUR'  # without them the notes page would be added
        self.upload('a.pdf', pdf((300, 400), (300, 400)), values=values)
        self.upload('b.png', png(300, 300, dpi=300), values=values)
        first = agreement.render(self.tr)
        self.assertEqual(first, agreement.render(self.tr))
        # the agreement page, two sheets (the two PDF pages are too wide to share a row), then the terms
        self.assertIn('Terms and Conditions', PdfReader(io.BytesIO(first)).pages[3].extract_text())

    def test_a_pdf_page_is_drawn_on_the_sheet_and_a_note_page_lists_problems(self):
        self.upload('a.pdf', pdf((300, 400)))
        self.upload('bad.png', b'nope')
        data, report = agreement.render_with_report(self.tr)
        pages = PdfReader(io.BytesIO(data)).pages
        text = ' '.join(p.extract_text() for p in pages)
        self.assertIn('receipt page 1', text)  # the uploaded page's own text
        self.assertIn('Receipts: notes', text)
        self.assertIn('bad.png', text)
        self.assertEqual(len(report.skipped), 1)

    def signed_pages(self):
        signing = agreement.Signing(name='Zoe Doe', email='zoe@example.org', signed_at=timezone.now(), ip_address='',
                                    agreement_sha256='0' * 64)
        return [p.extract_text() for p in PdfReader(io.BytesIO(agreement.render(self.tr, signing))).pages]

    def test_the_notes_and_the_terms_come_after_the_receipts_and_before_the_signature_page(self):
        self.upload('a.png', png(300, 300, dpi=300))
        pages = self.signed_pages()
        for page, title in zip(pages, ('Receipt summary', 'a.png', 'Receipts: notes', 'Terms and Conditions')):
            self.assertIn(title, page)
        self.assertIn('Signature record', pages[-1])

    def test_the_signature_is_on_page_1_under_the_agreement_however_many_receipts_there_are(self):
        for receipts_more in (1, 40):
            for n in range(receipts_more):
                self.upload(f'r{n}.png', png(300, 300, dpi=300), values='Total: 1\nCurrency: EUR')
            with self.subTest(receipts=self.tr.documents.count()):
                first, *_ = pages = self.signed_pages()
                self.assertLess(first.index('I confirm that'), first.index('Zoe Doe, signed on'))
                # Signing adds the record and moves nothing, so what was read is what is signed.
                unsigned = PdfReader(io.BytesIO(agreement.render(self.tr))).pages
                self.assertEqual(len(unsigned) + 1, len(pages))
                self.assertIn('Not signed yet', unsigned[0].extract_text())

    def test_many_receipts_run_onto_more_sheets(self):
        for n in range(8):
            self.upload(f'r{n}.pdf', pdf((500, 700)))
        items, _ = self.laid_out()
        self.assertGreater(max(i.sheet for i in items), 0)


class ReceiptsCsvTests(ReceiptCase):
    def table(self):
        _, report = agreement.render_with_report(self.tr)
        return list(csv.DictReader(io.StringIO(report.csv.decode()))), report

    def test_one_row_per_receipt_with_the_labels_as_columns_and_a_reliable_id(self):
        a = self.upload('a.png', png(300, 300, dpi=300), values='Total: 12.50\nCurrency: eur\nShop: Cafe')
        b = self.upload('b.png', png(300, 300, dpi=300), values='Total: 3\nCurrency: USD\nDate: 2099-05-02')
        rows, _ = self.table()
        self.assertEqual(list(rows[0]), ['receipt_id', 'kind', 'source_file', 'packed_page', 'Currency', 'Total', 'Shop', 'Date', 'flags'])
        self.assertEqual([r['receipt_id'] for r in rows], [f'{self.tr.reference}-R{a.pk}', f'{self.tr.reference}-R{b.pk}'])
        self.assertEqual((rows[0]['Currency'], rows[0]['Total'], rows[0]['Shop'], rows[0]['Date']), ('EUR', '12.50', 'Cafe', ''))
        self.assertEqual(rows[0]['flags'], '')

    def test_the_id_is_the_one_printed_under_the_scan(self):
        a = self.upload('a.png', png(300, 300, dpi=300), values='Total: 1\nCurrency: EUR')
        items, _ = self.laid_out()
        self.assertTrue(items[0].caption.startswith(f'{self.tr.reference}-R{a.pk} '))

    def test_a_multi_page_receipt_is_one_row_pointing_at_its_first_page(self):
        self.upload('trip.pdf', pdf((300, 400), (300, 400), (300, 400)), values='Total: 90\nCurrency: EUR')
        self.upload('b.png', png(300, 300, dpi=300), values='Total: 1\nCurrency: EUR')
        rows, _ = self.table()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['packed_page'], '2')  # page 1 is the agreement
        self.assertEqual(rows[1]['packed_page'], '4')  # it shares the last sheet

    def test_missing_currency_and_invalid_totals_are_flagged_and_left_blank(self):
        self.upload('a.png', png(300, 300, dpi=300), values='Total: 12.50')
        self.upload('b.png', png(300, 300, dpi=300), values='Total: 1,234\nCurrency: EUR')  # 1.234 or 1234?
        self.upload('c.png', png(300, 300, dpi=300), values='Total: abc\nCurrency: EURO')
        self.upload('d.png', png(300, 300, dpi=300), values='Currency: EUR')
        rows, report = self.table()
        self.assertEqual((rows[0]['Currency'], rows[0]['Total']), ('', '12.50'))
        self.assertIn('currency is missing', rows[0]['flags'])
        self.assertEqual(rows[1]['Total'], '')
        self.assertIn('not a plain number', rows[1]['flags'])
        self.assertEqual((rows[2]['Currency'], rows[2]['Total']), ('', ''))
        self.assertIn('total is missing', rows[3]['flags'])
        self.assertEqual(len(report.problems), 5)  # and they are told on the notes page too

    def test_totals_are_decimal_and_plain(self):
        self.assertEqual(receipts.parse_total('1,234.50'), Decimal('1234.50'))
        self.assertEqual(receipts.parse_total('-5.25'), Decimal('-5.25'))
        self.assertEqual(receipts.parse_total('0.1'), Decimal('0.1'))
        for bad in ('1,234', '1.234,50', '€5', '5 EUR', '1e3', 'NaN', 'Infinity', '+5', '', '1,23.4'):
            self.assertIsNone(receipts.parse_total(bad), bad)

    def test_there_are_no_sum_rows(self):
        self.upload('a.png', png(300, 300, dpi=300), values='Total: 1\nCurrency: EUR')
        self.upload('b.png', png(300, 300, dpi=300), values='Total: 2\nCurrency: EUR')
        rows, _ = self.table()
        self.assertEqual(len(rows), 2)

    def test_text_a_spreadsheet_would_run_is_defused_but_negative_numbers_are_not(self):
        self.upload('=cmd.png', png(300, 300, dpi=300),
                    values='Total: -5.00\nCurrency: EUR\nShop: =HYPERLINK("x")\nNote: +1\nOwner: @me\nTip: -3.5\nMemo: -a')
        rows, _ = self.table()
        row = rows[0]
        self.assertEqual(row['source_file'], "'=cmd.png")
        self.assertEqual((row['Total'], row['Tip']), ('-5.00', '-3.5'))
        self.assertEqual((row['Shop'], row['Note'], row['Owner'], row['Memo']), ("'=HYPERLINK(\"x\")", "'+1", "'@me", "'-a"))
        self.assertEqual(receipts.safe('\t=1'), "'\t=1")
        self.assertEqual(receipts.safe('-1+1'), "'-1+1")
        self.assertEqual(receipts.safe('ok-'), 'ok-')

    def test_bad_lines_and_our_own_column_names_are_reported_not_used(self):
        self.upload('a.png', png(300, 300, dpi=300),
                    values='no colon here\nCaf\u00e9: x\nsource_file: spoof\nShop: a\nshop: b\nTotal: 1\nCurrency: EUR')
        rows, report = self.table()
        self.assertEqual((rows[0]['source_file'], rows[0]['Shop']), ('a.png', 'a'))
        self.assertEqual(len(report.problems), 4)

    def test_a_receipt_that_could_not_be_used_still_has_a_row_flagged_as_not_in_the_pdf(self):
        self.upload('bad.png', b'nope', values='Total: 1\nCurrency: EUR')
        rows, _ = self.table()
        self.assertEqual(rows[0]['packed_page'], '')
        self.assertIn('scan is not in the PDF', rows[0]['flags'])

    def test_no_receipts_means_no_csv(self):
        data, report = agreement.render_with_report(self.tr)
        self.assertIsNone(report.csv)
        self.assertEqual(PdfReader(io.BytesIO(data)).attachments, {})

    def test_receipts_csv_is_embedded_and_matches(self):
        self.upload('a.png', png(300, 300, dpi=300), values='Total: 1\nCurrency: EUR')
        data, report = agreement.render_with_report(self.tr)
        self.assertEqual(PdfReader(io.BytesIO(data)).attachments['receipts.csv'], [report.csv])
        self.assertEqual(data, agreement.render(self.tr))  # still the same bytes each time


class ReceiptSummaryTests(ReceiptCase):
    def make(self, n, currency='EUR', total='1.00', extra='', merchant=None):
        return self.upload(f'r{n}.png', png(300, 300, dpi=300), values=(
            f'Merchant: {merchant or "Shop " + str(n)}\nDate: 2099-05-02\nCategory: hotel\n'
            f'Total: {total}\nCurrency: {currency}\n{extra}'))

    def pages_text(self):
        data, report = agreement.render_with_report(self.tr)
        return [p.extract_text() for p in PdfReader(io.BytesIO(data)).pages], report

    def test_totals_are_per_currency_and_never_added_across_currencies(self):
        self.make(1, 'EUR', '10.10')
        self.make(2, 'EUR', '5.05')
        self.make(3, 'USD', '7.00')
        _, report = agreement.render_with_report(self.tr)
        _, _, totals, _ = receipts.summary_data(receipts.finalise(*self.items_report(report)))
        self.assertEqual(totals, {('EUR', 'receipt'): [2, Decimal('15.15')], ('USD', 'receipt'): [1, Decimal('7.00')]})
        text = self.pages_text()[0][0]
        self.assertIn('15.15', text)
        self.assertNotIn('22.15', text)

    def test_a_receipt_and_an_invoice_for_one_purchase_are_not_added_together(self):
        self.make(1, 'EUR', '342.00')
        self.upload('i.pdf', pdf((300, 400)), kind=DocumentKind.INVOICE, values='Total: 342.00\nCurrency: EUR')
        text = self.pages_text()[0][0]
        self.assertIn('Invoices', text)
        self.assertNotIn('684', text)

    def test_the_summary_comes_first_and_names_the_page_each_receipt_is_on(self):
        for total in (3, 60):  # the summary fits on page 1, and then it does not
            for n in range(self.tr.documents.count(), total):
                self.make(n)
            with self.subTest(receipts=total):
                pages, report = self.pages_text()
                self.assertIn('Receipt summary', pages[0])
                for row in csv.DictReader(io.StringIO(report.csv.decode())):
                    self.assertIn(f'{row["receipt_id"]} · {row["source_file"]}', pages[int(row['packed_page']) - 1])

    def items_report(self, report):
        items, _ = receipts.load(self.tr)
        receipts.layout(items, report)
        receipts.number_pages(items, 2)
        return items, report

    def test_summary_and_csv_come_from_the_same_rows(self):
        self.make(1, 'EUR', '10.10')
        self.make(2, 'USD', 'oops')
        data, report = agreement.render_with_report(self.tr)
        pdf_text = ' '.join(p.extract_text() for p in PdfReader(io.BytesIO(data)).pages)
        rows = list(csv.DictReader(io.StringIO(report.csv.decode())))
        for row in rows:
            self.assertIn(row['receipt_id'], pdf_text)
        good = [r for r in rows if not r['flags']]
        self.assertEqual(len(good), 1)
        self.assertIn('Totals by currency', pdf_text)
        self.assertIn('excluded from the totals', pdf_text.replace('\n', ' '))

    def test_flagged_receipts_are_listed_apart_and_left_out_of_the_totals(self):
        self.make(1, 'EUR', '10.00')
        self.make(2, 'EUR', '999.00', extra='')
        self.upload('nocur.png', png(300, 300, dpi=300), values='Total: 500')
        text = ' '.join(self.pages_text()[0])
        self.assertIn('Flagged receipts', text)
        self.assertIn('currency is missing', text)
        _, report = agreement.render_with_report(self.tr)
        table = receipts.finalise(*self.items_report(report))
        _, flagged, totals, _ = receipts.summary_data(table)
        self.assertEqual([r['source_file'] for r in flagged], ['nocur.png'])
        self.assertEqual(totals['EUR', 'receipt'][1], Decimal('1009.00'))

    def test_the_summary_shows_original_text_without_the_spreadsheet_quote(self):
        self.make(1, merchant='=SUM(A1)')
        pages, report = self.pages_text()
        self.assertIn("'=SUM(A1)", report.csv.decode())
        self.assertIn('=SUM(A1)', pages[0])
        self.assertNotIn("'=SUM", pages[0])

    def test_labels_that_do_not_fit_are_left_out_with_a_note_that_the_csv_has_them(self):
        self.make(1, extra='Table: 4\nTip: 2')
        first = self.pages_text()[0][0].replace('\n', ' ')
        self.assertIn('Other labels (Table, Tip)', first)
        self.assertIn('receipts.csv', first)
        self.assertNotIn('Table: 4', first)

    def test_long_text_wraps_and_a_very_long_value_is_cut_with_a_note(self):
        self.make(1, merchant='word ' * 300)
        self.assertIn('shortened here', self.pages_text()[0][0].replace('\n', ' '))

    def test_a_long_table_repeats_its_heading_and_the_totals_come_last(self):
        for n in range(80):
            self.make(n, merchant=f'A long merchant name that needs to wrap over a few lines number {n}')
        pages, _ = self.pages_text()
        with_table = [i for i, t in enumerate(pages) if 'Merchant' in t and 'Category' in t]
        self.assertGreaterEqual(len(with_table), 2)
        self.assertEqual([i for i, t in enumerate(pages) if 'Totals by currency' in t], with_table[-1:])

    def test_no_receipts_no_summary(self):
        pages, _ = self.pages_text()
        self.assertFalse(any('Receipt summary' in t for t in pages))
