"""
Uploaded receipts, laid out on the pages that follow the agreement.

Each image or PDF page keeps its real size where that is known, is shrunk only when it is too big
for a page, and is never enlarged. Small ones share a page. The uploaded files are only read.
Each receipt gets its file name, its total and what it was for printed beneath it, and the things a person should
know about (files left out, sizes guessed, receipts shrunk a lot) are collected in a ``Report``.

Images are drawn by reportlab. PDF pages are placed afterwards with pypdf, as vector, where
reportlab left room for them (see ``place_pdf_pages``).
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from decimal import Decimal
from functools import lru_cache

from django.core.files.storage import default_storage
from PIL import Image, ImageSequence
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.platypus import Flowable

from pypdf import PdfReader, PdfWriter, Transformation

from tsp.models import DocumentKind

# What the agreement's frame leaves for a sheet: A4 less the margins and the frame's 6 pt padding.
SHEET_W = A4[0] - 40 * mm - 12 - 1
SHEET_H = A4[1] - 45 * mm - 12 - 1
GAP = 8
CAPTION_FONT, CAPTION_SIZE, CAPTION_LEADING, CAPTION_LINES = 'NotoSans', 8, 10, 3
CAPTION_RESERVE = CAPTION_LEADING * CAPTION_LINES + 6
MIN_CELL_W = 45 * mm  # so a narrow receipt still has room for its caption

HEAVILY_SHRUNK = 0.5
MAX_PAGES_PER_FILE = 30
MAX_PIXELS = 60_000_000
MAX_EDGE_PIXELS = 2400  # about 200 dpi on an A4 page
GUESSED_DPI = 150
FORMATS = ['JPEG', 'PNG', 'GIF', 'TIFF', 'WEBP', 'BMP']


@dataclass
class Report:
    """What a person should know about the receipts pages."""

    skipped: list[tuple[str, str]] = field(default_factory=list)  # (file name, why)
    guessed: list[str] = field(default_factory=list)  # file names whose size is a guess
    shrunk: list[tuple[str, int]] = field(default_factory=list)  # (file name, percent of real size)
    shown: int = 0  # receipts placed, counting each page
    problems: list[tuple[str, str]] = field(default_factory=list)  # (receipt id, what is wrong with its values)
    rows: list[dict] = field(default_factory=list)  # one per receipt, for receipts.csv
    document_ids: list[int] = field(default_factory=list)  # the document behind each row
    csv: bytes | None = None  # receipts.csv, once the pages are known

    def lines(self):
        out = [f'{name}: not included, {why}.' for name, why in self.skipped]
        out += [f'{name}: no real size in the file, so it is shown at an assumed {GUESSED_DPI} dpi.'
                for name in self.guessed]
        out += [f'{name}: shrunk to {percent}% of its real size to fit the page, so small print may be hard to read.'
                for name, percent in self.shrunk]
        out += [f'{receipt}: {problem}' for receipt, problem in self.problems]
        return out

    def __bool__(self):
        return bool(self.skipped or self.guessed or self.shrunk or self.problems)


@dataclass
class Item:
    """One image, or one page of a PDF, with its size in points as it would print at real size."""

    name: str
    caption: str
    width: float
    height: float
    guessed: bool = False
    jpeg: bytes | None = None  # an image, ready to draw
    page: object = None  # a pypdf page, placed afterwards
    unit: float = 1.0  # a PDF page's UserUnit, in points
    document_id: int = 0
    packed_page: int = 0  # the page of the finished PDF it is drawn on, once built
    scale: float = 1.0
    # filled in by the layout
    sheet: int = 0
    x: float = 0
    y: float = 0

    @property
    def cell_w(self):
        return min(SHEET_W, max(self.width * self.scale, MIN_CELL_W))

    @property
    def cell_h(self):
        return self.height * self.scale + GAP / 2 + CAPTION_RESERVE


def _money(amount, currency):
    return f'{amount:,.2f} {currency}'.strip()


def receipt_id(document):
    """The ID that ties a receipts.csv row to its scan: printed under the scan, and it never changes."""
    return f'{document.request.reference}-R{document.pk}'


def _caption(document, page, pages):
    """The ID and file name first; the amount goes on a file's first page only, so it is not counted twice."""
    text = f'{receipt_id(document)} · {document.original_name}'
    if pages > 1:
        text += f' (page {page} of {pages})'
    if page > 1:
        return text
    # The receipt's own total, as in receipts.csv, because several receipts can back one cost.
    row, expense = _row(document, Report()), document.expense
    amount = _money(Decimal(row['Total']), row['Currency']) if row['Total'] else 'no total'
    return f'{text} · {expense.description}: {amount}' if expense else f'{text} · {amount}, cost not linked'


def _image_dpi(im):
    dpi = im.info.get('dpi')
    try:
        x, y = float(dpi[0]), float(dpi[1])
    except (TypeError, ValueError, IndexError):
        return None
    # 72 is what software writes when it does not know, so it is not treated as a real size.
    return (x, y) if 50 <= x <= 1200 and 50 <= y <= 1200 and (x, y) != (72.0, 72.0) else None


def _jpeg(frame):
    if frame.mode in ('RGBA', 'LA', 'P'):
        frame = frame.convert('RGBA')
        flat = Image.new('RGB', frame.size, 'white')
        flat.paste(frame, mask=frame.getchannel('A'))
        frame = flat
    else:
        frame = frame.convert('RGB')
    if max(frame.size) > MAX_EDGE_PIXELS:
        frame.thumbnail((MAX_EDGE_PIXELS, MAX_EDGE_PIXELS), Image.LANCZOS)
    out = io.BytesIO()
    # shortcut: JPEG at quality 85 loses a little on text-heavy PNG screenshots; keep PNG if it matters.
    frame.save(out, 'JPEG', quality=85)
    return out.getvalue()


@lru_cache(maxsize=64)  # shrunk copies, up to about 1 MB each
def _pictures(name):
    """
    One uploaded picture's page count, and each page as (width, height, size guessed, shrunk JPEG).

    Kept in memory: signing builds the agreement several times, and shrinking phone photos is the slow
    part. Every upload is stored under its own random name, so a kept copy is never out of date.
    """
    from PIL import ImageOps

    pictures = []
    with default_storage.open(name) as handle, Image.open(handle, formats=FORMATS) as im:
        if im.width * im.height > MAX_PIXELS:
            raise ValueError('the picture is too large to process')
        dpi = _image_dpi(im)
        dx, dy = dpi or (GUESSED_DPI, GUESSED_DPI)
        pages = getattr(im, 'n_frames', 1) if im.format == 'TIFF' else 1
        frames = ImageSequence.Iterator(im) if im.format == 'TIFF' else [im]
        for number, frame in enumerate(frames, 1):
            if number > MAX_PAGES_PER_FILE:
                break
            frame = ImageOps.exif_transpose(frame)
            pictures.append((frame.width / dx * 72, frame.height / dy * 72, dpi is None, _jpeg(frame)))
    return pages, pictures


def _image_items(document):
    pages, pictures = _pictures(document.file.name)
    return [Item(
        name=document.original_name, caption=_caption(document, number, pages), document_id=document.pk,
        width=width, height=height, guessed=guessed, jpeg=jpeg,
    ) for number, (width, height, guessed, jpeg) in enumerate(pictures, 1)]


def _pdf_items(document, data):
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(''):
        raise ValueError('the PDF is password protected')
    items = []
    total = len(reader.pages)
    writer = PdfWriter()  # pypdf only turns pages that belong to one
    for number, page in enumerate(reader.pages, 1):
        if number > MAX_PAGES_PER_FILE:
            break
        page = writer.add_page(page)
        page.transfer_rotation_to_content()
        box = page.cropbox
        unit = float(page.get('/UserUnit', 1) or 1)
        if not (box.width > 0 and box.height > 0):
            raise ValueError('a page has no size')
        items.append(Item(
            name=document.original_name, caption=_caption(document, number, total), document_id=document.pk,
            width=float(box.width) * unit, height=float(box.height) * unit, page=page, unit=unit,
        ))
    return items


# --- the label/value pairs that come with each upload, and receipts.csv -------------------------

FIXED_COLUMNS = ['receipt_id', 'source_file', 'packed_page']
LABEL_COLUMNS = ['Currency', 'Total']  # always present, in this order, after the fixed columns
FLAGS_COLUMN = 'flags'
RESERVED = {c.lower() for c in FIXED_COLUMNS + [FLAGS_COLUMN]}
LABEL = re.compile(r'[ -~]+')  # printable ASCII
# A plain number: digits with an optional decimal point, optionally negative. Commas only as
# thousands separators and only when a decimal point follows, because "1,234" could be 1.234.
TOTAL = re.compile(r'-?(?:\d+(?:\.\d+)?|\d{1,3}(?:,\d{3})+\.\d+)')
NEGATIVE_NUMBER = re.compile(r'-(?:\d+(?:\.\d*)?|\.\d+)')
CURRENCY = re.compile(r'[A-Za-z]{3}')


def parse_pairs(text):
    """
    ``Label: value`` lines to ({label: value}, problems). Nothing is guessed: a line that is not a
    pair, a label that is not ASCII or is one of our own columns, and a repeated label are reported
    and left out (the first of a repeated label wins).
    """
    pairs, seen, problems = {}, {}, []
    for number, line in enumerate((text or '').splitlines(), 1):
        if not line.strip():
            continue
        label, colon, value = line.partition(':')
        label, value = label.strip(), value.strip()
        if not colon or not label or not LABEL.fullmatch(label):
            problems.append(f'line {number} is not an ASCII "label: value" pair')
        elif label.lower() in RESERVED:
            problems.append(f'line {number}: "{label}" is a column Marvin fills in itself')
        elif label.lower() in seen:
            problems.append(f'line {number}: "{label}" is given twice; the first is kept')
        else:
            seen[label.lower()] = label
            pairs[label] = value
    return pairs, problems


def format_pairs(pairs):
    """The lines ``parse_pairs`` reads. A value is kept on one line, so it cannot pose as another pair."""
    return '\n'.join(f'{label}: {" ".join(str(value).split())}' for label, value in pairs.items() if value not in (None, ''))


def parse_total(value):
    """A Decimal, or None when it is not a plain number. Never rounded or repaired."""
    value = value.strip()
    return Decimal(value.replace(',', '')) if TOTAL.fullmatch(value) else None


def _row(document, report):
    """The values for one receipt, checked. What cannot be trusted is left blank and flagged, not guessed."""
    pairs, flags = parse_pairs(document.label_values)
    row = {'receipt_id': receipt_id(document), 'source_file': document.original_name, 'packed_page': ''}
    for key in LABEL_COLUMNS:  # Currency and Total match whatever the capitals
        label = next((l for l in pairs if l.lower() == key.lower()), None)
        row[key] = pairs.pop(label) if label else ''
    if document.expense:
        row['Category'] = document.expense.get_category_display()  # unless the receipt's own labels say otherwise
    for label, value in pairs.items():
        row[next((c for c in row if c.lower() == label.lower()), label)] = value
    code = row['Currency'].strip()
    if not code:
        flags.append('currency is missing')
    elif not CURRENCY.fullmatch(code):
        flags.append(f'currency "{code}" is not a three-letter code')
        row['Currency'] = ''
    else:
        row['Currency'] = code.upper()
    if not row['Total'].strip():
        flags.append('total is missing')
        row['Total'] = ''
    else:
        total = parse_total(row['Total'])
        if total is None:
            flags.append(f'total "{row["Total"]}" is not a plain number')
            row['Total'] = ''
        else:
            row['Total'] = format(total, 'f')
    row[FLAGS_COLUMN] = flags
    report.problems += [(row['receipt_id'], flag) for flag in flags]
    return row


def safe(value):
    """Text a spreadsheet would run as a formula gets a leading ' (a genuine negative number does not)."""
    text = str(value)
    if text[:1] in ('=', '+', '-', '@', '\t', '\r') and not NEGATIVE_NUMBER.fullmatch(text):
        return "'" + text
    return text


def finalise(items, report):
    """
    The receipts as final rows: each with the page its scan landed on, and every flag including
    "scan is not in the PDF". receipts.csv and the summary pages are both made from this, so they
    cannot disagree. Call it once the receipt pages have been drawn.
    """
    first_page = {}
    for item in items:
        first_page.setdefault(item.document_id, item.packed_page)
    table = []
    for row, document_id in zip(report.rows, report.document_ids):
        page = first_page.get(document_id) or ''
        flags = list(row[FLAGS_COLUMN]) + ([] if page else ['scan is not in the PDF'])
        table.append({**row, 'packed_page': page, FLAGS_COLUMN: flags})
    return table


def build_csv(table):
    """receipts.csv from ``finalise``: one row per receipt. None when there are no receipts."""
    if not table:
        return None
    labels = []
    for row in table:
        labels += [c for c in row if c not in FIXED_COLUMNS + LABEL_COLUMNS + [FLAGS_COLUMN] and c not in labels]
    columns = FIXED_COLUMNS + LABEL_COLUMNS + labels + [FLAGS_COLUMN]
    out = io.StringIO()
    writer = csv.writer(out, lineterminator='\r\n')
    writer.writerow([safe(c) for c in columns])
    for row in table:
        values = [row.get(c, '') for c in columns[:-1]] + ['; '.join(row[FLAGS_COLUMN])]
        writer.writerow([safe(v) for v in values])
    return out.getvalue().encode('utf-8')


# --- the summary pages after the last receipt ----------------------------------------------------

SUMMARY_COLUMNS = ['Merchant', 'Date', 'Category']  # between the page and the currency; matched whatever the capitals
CELL_LIMIT = 200  # a cell taller than a page cannot be laid out, so very long text is cut here (the CSV has it all)


def _cell(row, label):
    return next((v for k, v in row.items() if k.lower() == label.lower()), '')


def summary_data(table):
    """What the summary shows, from ``finalise``: the good rows, the flagged ones, totals per currency, extra labels."""
    good = [r for r in table if not r[FLAGS_COLUMN]]
    flagged = [r for r in table if r[FLAGS_COLUMN]]
    totals = {}  # currency -> [count, Decimal total]; currencies are never added together
    for row in good:
        entry = totals.setdefault(row['Currency'], [0, Decimal(0)])
        entry[0] += 1
        entry[1] += Decimal(row['Total'])
    shown = {c.lower() for c in FIXED_COLUMNS + LABEL_COLUMNS + SUMMARY_COLUMNS + [FLAGS_COLUMN, 'source_file']}
    extra = []
    for row in table:
        extra += [k for k in row if k.lower() not in shown and k.lower() not in [e.lower() for e in extra]]
    return good, flagged, dict(sorted(totals.items())), extra


def summary_story(table):
    """The summary as flowables: the table (heading repeated on each page), flagged receipts, then the totals."""
    from xml.sax.saxutils import escape

    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import KeepTogether, PageBreak, Paragraph, Spacer, Table, TableStyle

    cell = ParagraphStyle('cell', fontName=CAPTION_FONT, fontSize=8, leading=10)
    bold = ParagraphStyle('cellb', parent=cell, fontName='NotoSans-Bold')
    right = ParagraphStyle('cellr', parent=cell, alignment=2)
    right_bold = ParagraphStyle('cellrb', parent=right, fontName='NotoSans-Bold')
    heading = ParagraphStyle('h', fontName='NotoSans-Bold', fontSize=11, leading=14, spaceBefore=10, spaceAfter=4)
    title = ParagraphStyle('t', fontName='NotoSans-Bold', fontSize=16, leading=20, spaceAfter=6)
    cut = []

    def text(value, style):
        value = str(value)
        if len(value) > CELL_LIMIT:
            value = value[:CELL_LIMIT - 1] + '…'
            cut.append(1)
        return Paragraph(escape(value), style)  # the original text: no ' for spreadsheets here

    def grid(rows, widths):
        t = Table(rows, colWidths=widths, repeatRows=1)
        t.setStyle(TableStyle([
            ('GRID', (0, 0), (-1, -1), 0.3, colors.lightgrey), ('BACKGROUND', (0, 0), (-1, 0), colors.whitesmoke),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'), ('TOPPADDING', (0, 0), (-1, -1), 2), ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
        ]))
        return t

    good, flagged, totals, extra = summary_data(table)
    story = [PageBreak(), Paragraph('Receipt summary', title)]

    w = SHEET_W
    widths = [w * f for f in (0.18, 0.07, 0.2, 0.12, 0.14, 0.11, 0.18)]
    head = [text(h, bold) for h in ('Receipt', 'Page', 'Merchant', 'Date', 'Category', 'Currency')] + [text('Total', right_bold)]
    rows = [head] + [
        [text(r['receipt_id'], cell), text(r['packed_page'], cell)]
        + [text(_cell(r, c), cell) for c in SUMMARY_COLUMNS]
        + [text(r['Currency'], cell), text(r['Total'], right)] for r in good
    ]
    story.append(grid(rows, widths) if good else Paragraph('No receipt has all the values needed to list it here.', cell))

    if flagged:
        story += [Paragraph('Flagged receipts: not in the totals below', heading),
                  Paragraph('These receipts have a missing or invalid value, or no scan in this PDF. '
                            'They are excluded from the totals until the values are fixed.', cell), Spacer(1, 4)]
        rows = [[text(h, bold) for h in ('Receipt', 'Page', 'File', 'Why')]] + [
            [text(r['receipt_id'], cell), text(r['packed_page'] or '-', cell), text(r['source_file'], cell),
             text('; '.join(r[FLAGS_COLUMN]), cell)] for r in flagged]
        story.append(grid(rows, [w * f for f in (0.2, 0.07, 0.24, 0.49)]))

    notes = []
    if extra:
        notes.append(f'Other labels ({", ".join(extra)}) are not shown here. They are in receipts.csv, attached to this PDF.')
    if cut:
        notes.append('Long text is shortened here. receipts.csv has it in full.')
    story += [Paragraph(n, cell) for n in notes]

    # Last, and kept together so it is never split from its heading.
    rows = [[text('Currency', bold), text('Receipts', right_bold), text('Total', right_bold)]]
    rows += [[text(code, cell), text(count, right), text(format(total, 'f'), right)] for code, (count, total) in totals.items()]
    story.append(KeepTogether([
        Paragraph('Totals by currency', heading),
        grid(rows, [w * 0.2, w * 0.2, w * 0.3]) if totals else Paragraph('Nothing to total.', cell),
        Paragraph('Each currency is totalled on its own; different currencies are never added together.', cell),
    ]))
    return story


class Summary(Flowable):
    """
    Stands in for the summary until platypus reaches it. By then every receipt sheet has been drawn,
    so each scan's page is known. It claims to be too tall, which makes platypus ask it to ``split``,
    and the split returns the real tables.
    """

    def __init__(self, items, report):
        super().__init__()
        self.items, self.report = items, report

    def wrap(self, availW, availH):
        return availW, availH + 1

    def split(self, availW, availH):
        return summary_story(finalise(self.items, self.report))[1:]  # the page break is already before this


def documents(travel_request):
    """The receipts and invoices, in the order they are printed."""
    return (travel_request.documents.filter(kind__in=[DocumentKind.RECEIPT, DocumentKind.INVOICE])
            .select_related('expense').order_by('created_at', 'pk'))


def incomplete(travel_request):
    """The file names of receipts without a usable currency or total. Signing waits until they have both."""
    rows = [_row(document, Report()) for document in documents(travel_request)]
    return [row['source_file'] for row in rows if not (row['Currency'] and row['Total'])]


def differences(travel_request):
    """
    A sentence for each cost line whose receipts add up to something else than its actual cost.

    Only a warning: finance pays on the actual cost, and the receipts are the evidence. Only receipts
    in the line's own currency count, because different currencies are never added together.
    """
    totals = {}  # expense -> {kind: Decimal}
    for document in documents(travel_request):
        row, expense = _row(document, Report()), document.expense
        if expense and row['Total'] and row['Currency'] == expense.actual_currency:
            by_kind = totals.setdefault(expense, {})
            by_kind[document.kind] = by_kind.get(document.kind, 0) + Decimal(row['Total'])
    out = []
    for expense, by_kind in totals.items():
        # One purchase often has a receipt and an invoice, so either kind may match on its own.
        if expense.actual_amount is None or expense.actual_amount in (*by_kind.values(), sum(by_kind.values())):
            continue
        shown = ' and '.join(f'{_money(amount, expense.actual_currency)} in {kind}s' for kind, amount in by_kind.items())
        out.append(f'{expense.description}: the actual cost is {_money(expense.actual_amount, expense.actual_currency)}, '
                   f'but there is {shown}.')
    return out


def to_check(travel_request):
    """What the requester should look at before signing, while they can still put it right."""
    items, report = load(travel_request)
    layout(items, report)
    # Most phone photos have no real size, so for them neither the guess nor the shrinking means anything.
    report.shrunk = [(name, percent) for name, percent in report.shrunk if name not in report.guessed]
    report.guessed.clear()
    # By file name, because the receipt's ID only appears in the PDF.
    report.problems = [(row['source_file'], ', '.join(row[FLAGS_COLUMN]) + '.') for row in report.rows if row[FLAGS_COLUMN]]
    return report.lines() + differences(travel_request)


def load(travel_request):
    """Every receipt and invoice as items, and a report listing what could not be used."""
    report = Report()
    items = []
    for document in documents(travel_request):
        report.rows.append(_row(document, report))
        report.document_ids.append(document.pk)
        try:
            with document.file.open('rb') as handle:
                data = handle.read()
            is_pdf = data[:1024].lstrip().startswith(b'%PDF-')
            found = _pdf_items(document, data) if is_pdf else _image_items(document)
        except FileNotFoundError:
            report.skipped.append((document.original_name, 'the file is missing from storage'))
            continue
        except Exception as error:  # a bad upload must not stop the agreement being made
            reason = str(error) if isinstance(error, ValueError) else 'it is not a PDF, PNG or JPEG that can be read'
            report.skipped.append((document.original_name, reason))
            continue
        if not found:
            report.skipped.append((document.original_name, 'it has no pages'))
        items += found
    return items, report


def layout(items, report):
    """
    Scale each item (down only), then pack them in upload order, left to right in rows, onto sheets.

    Returns how many sheets there are.
    """
    sheets = 1 if items else 0
    x = y = row = 0
    sheet = 0
    for item in items:
        item.scale = min(1.0, SHEET_W / item.width, (SHEET_H - CAPTION_RESERVE - GAP) / item.height)
        if x and x + item.cell_w > SHEET_W:
            x, y, row = 0, y + row + GAP, 0
        if y + item.cell_h > SHEET_H:
            sheet, x, y, row = sheet + 1, 0, 0, 0
        item.sheet, item.x, item.y = sheet, x, y
        x += item.cell_w + GAP
        row = max(row, item.cell_h)
        sheets = sheet + 1
        if item.guessed and item.name not in report.guessed:
            report.guessed.append(item.name)
        if item.scale < HEAVILY_SHRUNK and all(item.name != n for n, _ in report.shrunk):
            report.shrunk.append((item.name, round(item.scale * 100)))
    report.shown = len(items)
    return sheets


class ReceiptSheet(Flowable):
    """One full page of receipts. Images are drawn here; PDF pages are only noted for ``place_pdf_pages``."""

    def __init__(self, items, placements):
        super().__init__()
        self.items, self.placements = items, placements

    def wrap(self, availW, availH):
        return SHEET_W, SHEET_H

    def draw(self):
        canvas = self.canv
        for item in self.items:
            w, h = item.width * item.scale, item.height * item.scale
            top = SHEET_H - item.y
            bottom = top - h
            if item.jpeg:
                canvas.drawImage(ImageReader(io.BytesIO(item.jpeg)), item.x, bottom, w, h)
            else:
                # Absolute position on the page, to put the PDF page there later.
                ax, ay = canvas.absolutePosition(item.x, bottom)
                self.placements.append((canvas.getPageNumber() - 1, item, ax, ay))
            item.packed_page = canvas.getPageNumber()
            canvas.setStrokeColor(colors.lightgrey)
            canvas.setLineWidth(0.4)
            canvas.rect(item.x, bottom, w, h)
            canvas.setFillColor(colors.black)
            canvas.setFont(CAPTION_FONT, CAPTION_SIZE)
            lines = simpleSplit(item.caption, CAPTION_FONT, CAPTION_SIZE, item.cell_w)
            if len(lines) > CAPTION_LINES:
                lines = lines[:CAPTION_LINES]
                lines[-1] = lines[-1][:-1] + '…'
            for number, line in enumerate(lines):
                canvas.drawString(item.x, bottom - GAP / 2 - CAPTION_SIZE - number * CAPTION_LEADING, line)


def sheets(items, count, placements):
    return [ReceiptSheet([i for i in items if i.sheet == n], placements) for n in range(count)]


def finish(base: bytes, placements, csv_bytes: bytes | None) -> bytes:
    """
    Put each uploaded PDF page onto the page reportlab left room for it, and attach receipts.csv.
    Nothing uploaded is changed.
    """
    if not placements and not csv_bytes:
        return base
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(base)))
    for page_index, item, x, y in placements:
        box = item.page.cropbox
        s = item.scale * item.unit  # source units to points, then the shrink
        move = Transformation().translate(-float(box.left), -float(box.bottom)).scale(s, s).translate(x, y)
        # shortcut: content outside the crop box is not clipped, so it can spill over a neighbour;
        # clip with a rectangle if scans with oversized content turn up.
        writer.pages[page_index].merge_transformed_page(item.page, move)
    if csv_bytes:
        writer.add_attachment('receipts.csv', csv_bytes)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()
