"""
The reimbursement agreement as a sealed PDF.

The requester reads the agreement, ticks the box and types a fresh code from their
authenticator app. The code proves they approved it; it does not sign the file. Marvin then
adds a signature record page and seals the PDF with the organisation's certificate, so any
later change to the file shows up. The evidence is the code check, the audit log and the seal
together. The seal comes from a self-signed certificate, so PDF readers will call it untrusted.

The key and certificate are PEM text in ``AGREEMENT_SIGNING_KEY`` and ``AGREEMENT_SIGNING_CERT``
(see ``manage.py make_signing_cert``), kept in the environment and never in the database.
"""

from __future__ import annotations

import hashlib
import io
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from xml.sax.saxutils import escape

import markdown
from django.conf import settings
from django.template.loader import render_to_string
from reportlab import rl_config
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from marvin.branding import branding
from tsp.models import DocumentKind
from tsp.services import receipts
from reportlab.platypus import (
    BalancedColumns, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
)

# Photos go into the PDF as they are, not rewritten as text, which took most of the time and a quarter more space.
rl_config.useA85 = 0

FONT_DIR = Path(__file__).resolve().parent.parent / 'assets' / 'fonts'
SIGNATURE_FONT = 'CedarvilleCursive'
SIGNATURE_FONT_SIZE = 12
LARGE_SIGNATURE_SIZE = 28  # under the agreement on page 1

# Noto Sans is embedded for everything else, so names and descriptions in Latin, Greek and
# Cyrillic scripts print. It has no Arabic, Indic or CJK letters; those would print as empty boxes.
BODY_FONT, BODY_BOLD, BODY_ITALIC = 'NotoSans', 'NotoSans-Bold', 'NotoSans-Italic'

pdfmetrics.registerFont(TTFont(SIGNATURE_FONT, str(FONT_DIR / 'Cedarville-Cursive.ttf')))
for _name, _file in ((BODY_FONT, 'NotoSans-Regular.ttf'), (BODY_BOLD, 'NotoSans-Bold.ttf'),
                     (BODY_ITALIC, 'NotoSans-Italic.ttf')):
    pdfmetrics.registerFont(TTFont(_name, str(FONT_DIR / _file)))
pdfmetrics.registerFontFamily(BODY_FONT, normal=BODY_FONT, bold=BODY_BOLD, italic=BODY_ITALIC, boldItalic=BODY_BOLD)


class NotConfigured(Exception):
    """The signing key or certificate is not set, so nothing can be sealed."""


@dataclass(frozen=True)
class Signing:
    """Who signed, and when and how, as printed on the signature record page."""

    name: str
    email: str
    signed_at: datetime
    ip_address: str
    agreement_sha256: str


def consent_text() -> str:
    """The exact words the requester agrees to. They are printed in the PDF, so the hash covers them."""
    return (
        'I confirm that I have provided all relevant receipts and invoices, as attached to this document. I agree to the '
        'terms and conditions and the privacy policy of the travel support plan, as appended to the end of this document.'
    )


def digest(pdf: bytes) -> str:
    return hashlib.sha256(pdf).hexdigest()


def _styles():
    base = getSampleStyleSheet()
    return {
        'title': ParagraphStyle('t', parent=base['Title'], fontName=BODY_BOLD, fontSize=18, spaceAfter=2),
        'sub': ParagraphStyle('s', parent=base['Normal'], fontName=BODY_FONT, alignment=1, textColor=colors.grey,
                              spaceAfter=10),
        'h': ParagraphStyle('h', parent=base['Heading3'], fontName=BODY_BOLD, spaceBefore=10),
        'body': ParagraphStyle('b', parent=base['Normal'], fontName=BODY_FONT, fontSize=10, leading=14),
        'amount': ParagraphStyle('a', parent=base['Normal'], fontName=BODY_FONT, fontSize=10, leading=14, alignment=2),
        'small': ParagraphStyle('sm', parent=base['Normal'], fontName=BODY_FONT, fontSize=8, leading=10,
                                textColor=colors.grey),
        'fine': ParagraphStyle('f', fontName=BODY_FONT, bulletFontName=BODY_FONT, fontSize=7, bulletFontSize=7, leading=8.75,
                               spaceAfter=3),
        'fine-h': ParagraphStyle('fh', fontName=BODY_BOLD, fontSize=8, leading=10, spaceBefore=4, spaceAfter=2),
        # The name in the signature font, 12 point, as the organisation asked.
        'signature': ParagraphStyle('sig', parent=base['Normal'], fontName=SIGNATURE_FONT,
                                    fontSize=SIGNATURE_FONT_SIZE, leading=SIGNATURE_FONT_SIZE + 6),
    }


def signature_font(name: str) -> str:
    """The signature font, unless it lacks a letter of the name; then a plain italic, so it is never blank."""
    glyphs = pdfmetrics.getFont(SIGNATURE_FONT).face.charToGlyph
    return SIGNATURE_FONT if all(ord(ch) in glyphs or ch.isspace() for ch in name) else BODY_ITALIC


def _p(text, style):
    return Paragraph(escape(str(text)), style)


def _money(amount, currency):
    return f'{amount:,.2f} {currency}'.strip()


def _numbers_story(travel_request, st):
    """Who and what this is about, and for every cost what was approved, what was spent and what is paid."""
    event = travel_request.event
    requester = travel_request.user
    story = [
        _p(settings.BRAND_ORG_NAME, st['title']),
        _p(f'{settings.BRAND_TAGLINE}: Reimbursement Agreement', st['sub']),
    ]
    approved_on = f'{travel_request.approved_at:%d %B %Y}' if travel_request.approved_at else '-'
    details = [  # side by side, to leave page 1 room for the receipts
        ['Request ID', travel_request.reference, 'Event', event.name],
        ['Requester', requester.get_full_name() or requester.username, 'Location', event.location],
        ['Approved', approved_on, 'Dates', f'{event.start_date:%d %B %Y} to {event.end_date:%d %B %Y}'],
    ]
    table = Table([[_p(cell, st['body']) for cell in row] for row in details],
                  colWidths=[receipts.SHEET_W * f for f in (0.15, 0.32, 0.13, 0.40)], hAlign='LEFT')
    table.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
                               ('LEFTPADDING', (0, 0), (-1, -1), 0)]))
    story += [table, _p('Expenses', st['h'])]

    def line(first, second, *amounts, bold=False):
        styles = [ParagraphStyle('bold', parent=st[s], fontName=BODY_BOLD) if bold else st[s] for s in ('body', 'amount')]
        return [_p(first, styles[0]), _p(second, styles[0])] + [
            Paragraph(escape(a).replace('\n', '<br/>'), styles[1]) for a in amounts]

    def total(amounts):  # each currency on its own line
        return '\n'.join(_money(amount, currency) for currency, amount in amounts) or '-'

    rows = [line('Category', 'Description', 'Approved', 'Actual cost', 'To be paid')]
    for expense in travel_request.expenses.all():
        if expense.approved_amount is None:
            continue
        currency = expense.approved_currency or expense.estimated_currency
        spent = paid = '-'
        if expense.actual_amount is not None:
            spent = _money(expense.actual_amount, expense.actual_currency)
            paid = 'finance to settle' if expense.has_currency_mismatch() else _money(expense.payable_amount(), currency)
        rows.append(line(expense.get_category_display(), expense.description,
                         _money(expense.approved_amount, currency), spent, paid))
    known = travel_request.has_all_actual_amounts() and not travel_request.expenses_needing_a_decision()
    rows.append(line('Total', '', total(travel_request.totals_approved()), total(travel_request.totals_actual()),
                     total(travel_request.totals_payable()) if known else '-', bold=True))
    last = len(rows) - 1
    spans = [('SPAN', (0, last), (1, last))]
    advance = travel_request.advance_payment()
    if advance:
        rows.append(line('Advance already paid', '', '', '', _money(advance.amount, advance.currency)))
        rows += [line('Left to be paid' if amount >= 0 else 'To be paid back', '', '', '', _money(abs(amount), currency), bold=True)
                 for currency, amount in (travel_request.amount_still_to_pay() if known else [])]
        spans += [('SPAN', (0, n), (3, n)) for n in range(last + 1, len(rows))]
    expenses = Table(rows, colWidths=[receipts.SHEET_W * f for f in (0.17, 0.29, 0.18, 0.18, 0.18)], repeatRows=1, hAlign='LEFT')
    expenses.setStyle(TableStyle([
        ('GRID', (0, 0), (-1, -1), 0.4, colors.grey), ('BACKGROUND', (0, 0), (-1, 0), colors.whitesmoke),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'), *spans,
    ]))
    return story + [expenses, _p('Each cost is paid at the lower of the approved amount and the actual cost.', st['small'])]


def _agreed(signing, st):
    """
    The agreement with the signature right under it, never split over two pages.

    Before signing the same space is left empty, so the signed file has the same pages as the one they read.
    """
    name, below = '', 'Not signed yet'
    if signing:
        font = signature_font(signing.name)
        width = max(1, pdfmetrics.stringWidth(signing.name, font, LARGE_SIGNATURE_SIZE))
        size = min(LARGE_SIGNATURE_SIZE, LARGE_SIGNATURE_SIZE * 150 * mm / width)  # a long name gets smaller, not cut
        name = Paragraph(escape(signing.name), ParagraphStyle('large', fontName=font, fontSize=size, leading=size * 1.2))
        below = f'{signing.name}, signed on {signing.signed_at.astimezone(timezone.utc):%d %B %Y at %H:%M} UTC'
    signature = Table([[name], [_p(below, st['small'])]], colWidths=[160 * mm], rowHeights=[16 * mm, 6 * mm], hAlign='LEFT')
    signature.setStyle(TableStyle([
        ('LINEABOVE', (0, 1), (-1, 1), 0.6, colors.black), ('VALIGN', (0, 0), (-1, 0), 'BOTTOM'), ('LEFTPADDING', (0, 0), (-1, -1), 0),
    ]))
    return KeepTogether([_p('Agreement', st['h']), _p(consent_text(), st['body']), signature])


def _record_story(travel_request, signing, st):
    rows = [
        ('Signed by', None),
        ('Account', signing.email),
        ('Request', travel_request.reference),
        ('Signed at (UTC)', f'{signing.signed_at.astimezone(timezone.utc):%Y-%m-%d %H:%M:%S}'),
        ('IP address', signing.ip_address or 'not recorded'),
        ('Checked with', 'A one-time code from the signer\'s authenticator app, entered at signing'),
        ('Terms version', settings.TERMS_VERSION),
        ('Agreement SHA-256', signing.agreement_sha256),
    ]
    cells = []
    for label, value in rows:
        if value is None:
            # The printed name sits beside the same name in the signature font.
            style = ParagraphStyle('sig-name', parent=st['signature'], fontName=signature_font(signing.name))
            value = Table([[Paragraph(escape(signing.name), style), _p(f'({signing.name})', st['small'])]],
                          colWidths=[80 * mm, 80 * mm])
        else:
            value = _p(value, st['body'])
        cells.append([_p(label, st['body']), value])
    table = Table(cells, colWidths=[40 * mm, 120 * mm])
    table.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LINEBELOW', (0, 0), (-1, -1), 0.3, colors.lightgrey)]))
    return [
        PageBreak(), _p('Signature record', st['title']),
        _p('The agreement on the previous pages was approved by the person named below.', st['sub']),
        table, Spacer(1, 6 * mm),
        _p(f'This file is sealed with the digital signature of {settings.BRAND_ORG_NAME}. Changing it afterwards '
           'breaks the seal. The seal comes from a self-signed certificate, so a PDF reader may call it untrusted: '
           'it shows the file is unchanged, not who made the certificate.', st['small']),
    ]


def _draw_footer(canvas, doc, travel_request, signing):
    """On every page of a signed agreement: who signed, in the signature font, and where we are."""
    canvas.saveState()
    width, _ = A4
    y = 11 * mm
    canvas.setStrokeColor(colors.lightgrey)
    canvas.line(20 * mm, y + 7 * mm, width - 20 * mm, y + 7 * mm)
    canvas.setFont(BODY_FONT, 8)
    canvas.setFillColor(colors.grey)
    canvas.drawString(20 * mm, y + 1.2 * mm, 'Signed by')
    canvas.setFillColor(colors.black)
    canvas.setFont(signature_font(signing.name), SIGNATURE_FONT_SIZE)
    canvas.drawString(36 * mm, y, signing.name)
    canvas.setFont(BODY_FONT, 8)
    canvas.setFillColor(colors.grey)
    canvas.drawRightString(width - 20 * mm, y + 1.2 * mm, f'{travel_request.reference} · page {canvas.getPageNumber()}')
    canvas.restoreState()


def _small_print(tag, text, st):
    """One block of a legal text, from its HTML."""
    if tag == 'table':
        rows = [[Paragraph(cell, st['fine-h' if kind == 'h' else 'fine'])
                 for kind, cell in re.findall(r'<t([hd])>(.*?)</t\1>', row, re.S)] for row in re.findall(r'<tr>(.*?)</tr>', text, re.S)]
        table = Table(rows, colWidths=[f'{100 / len(rows[0])}%'] * len(rows[0]), repeatRows=1)
        table.setStyle(TableStyle([('GRID', (0, 0), (-1, -1), 0.3, colors.lightgrey), ('VALIGN', (0, 0), (-1, -1), 'TOP')]))
        return table
    return Paragraph(text, st['fine-h' if tag.startswith('h') else 'fine'], bulletText='•' if tag == 'li' else None)


def _legal_story(st):
    """What they agree to, in full, as small print in two columns: a link could change after they signed."""
    story = []
    for name in ('terms', 'privacy'):
        html = markdown.markdown(render_to_string(f'legal/{name}.md', branding(None)), extensions=['tables'])
        (_, title), *blocks = re.findall(r'<(h\d|p|li|table)>(.*?)</\1>', re.sub('</?code>', '', html), re.S)
        story += [PageBreak(), Paragraph(title, st['h']), BalancedColumns(
            [_small_print(tag, text, st) for tag, text in blocks], innerPadding=6 * mm, leftPadding=0, rightPadding=0)]
    return story


def _document(out, travel_request):
    return SimpleDocTemplate(out, pagesize=A4, invariant=1, title=f'Agreement {travel_request.reference}',
                             author=settings.BRAND_ORG_NAME, leftMargin=20 * mm, rightMargin=20 * mm,
                             topMargin=20 * mm, bottomMargin=25 * mm)


def _page_count(story, travel_request):
    doc = _document(io.BytesIO(), travel_request)
    doc.build(story)
    return doc.page


def render_with_report(travel_request, signing: Signing | None = None):
    """
    The agreement as PDF bytes, and the receipts ``Report``: what was left out, guessed or shrunk,
    and ``report.csv``, the same receipts.csv that is attached to the PDF.

    First the numbers, the receipts in one table and the agreement with its signature, then the receipts
    themselves, notes when something needs saying, the terms and privacy policy, and the signature record.
    """
    st = _styles()
    items, report = receipts.load(travel_request)
    count = receipts.layout(items, report)

    def front(first_receipt_page, signature_first):
        receipts.number_pages(items, first_receipt_page)
        table = receipts.finalise(items, report)
        summary, agreed = receipts.summary_story(table) if table else [], [_agreed(signing, st)]
        return _numbers_story(travel_request, st) + (agreed + summary if signature_first else summary + agreed)

    # The summary names the page of every receipt, so the pages before them are counted first. When it does not
    # all fit on page 1, the signature goes above the summary, which keeps it on page 1.
    signature_first = _page_count(front(2, False), travel_request) > 1
    story = front(_page_count(front(2, signature_first), travel_request) + 1, signature_first)

    placements = []
    for sheet in receipts.sheets(items, count, placements):
        story += [PageBreak(), sheet]
    if report:
        story += [PageBreak(), _p('Receipts: notes', st['title'])]
        story += [_p(line, st['body']) for line in report.lines()]
    story += _legal_story(st)
    out = io.BytesIO()
    doc = _document(out, travel_request)
    if signing:
        story += _record_story(travel_request, signing, st)
        def footer(canvas, doc):
            _draw_footer(canvas, doc, travel_request, signing)
        doc.build(story, onFirstPage=footer, onLaterPages=footer)
    else:
        doc.build(story)
    report.csv = receipts.build_csv(receipts.finalise(items, report))
    return receipts.finish(out.getvalue(), placements, report.csv), report


def render(travel_request, signing: Signing | None = None) -> bytes:
    """
    The agreement and the receipts as PDF bytes; with ``signing``, followed by the signature record page.

    Without ``signing`` the same request and receipts always give the same bytes (``invariant``),
    because the requester signs the hash of the file they were shown.

    shortcut: Noto Sans has no Arabic, Indic or CJK letters, so such names print as empty boxes.
    Add the matching Noto font and pick it per script when someone needs it.
    """
    return render_with_report(travel_request, signing)[0]


def _signer():
    from pyhanko.keys import load_certs_from_pemder_data, load_private_key_from_pemder_data
    from pyhanko.sign import signers
    from pyhanko_certvalidator.registry import SimpleCertificateStore

    key_pem, cert_pem = settings.AGREEMENT_SIGNING_KEY, settings.AGREEMENT_SIGNING_CERT
    if not key_pem or not cert_pem:
        raise NotConfigured('AGREEMENT_SIGNING_KEY and AGREEMENT_SIGNING_CERT are not set.')
    cert = next(iter(load_certs_from_pemder_data(cert_pem.encode())))
    key = load_private_key_from_pemder_data(key_pem.encode(), passphrase=None)
    return signers.SimpleSigner(
        signing_cert=cert, signing_key=key, cert_registry=SimpleCertificateStore.from_certs([cert]),
    )


def seal(pdf: bytes, reason='Agreement approved with an authenticator code') -> bytes:
    """Seal the PDF with the organisation's certificate. Raises ``NotConfigured`` if there is none."""
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.sign import signers

    signer = _signer()
    writer = IncrementalPdfFileWriter(io.BytesIO(pdf))
    meta = signers.PdfSignatureMetadata(field_name='MarvinSeal', reason=reason, name=settings.BRAND_ORG_NAME)
    return signers.sign_pdf(writer, meta, signer=signer).getvalue()


def make_self_signed(common_name: str, days: int = 3650) -> tuple[str, str]:
    """A new key and a self-signed certificate for it, both as PEM text."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=days))
        .add_extension(x509.KeyUsage(
            digital_signature=True, content_commitment=True, key_encipherment=False, data_encipherment=False,
            key_agreement=False, key_cert_sign=False, crl_sign=False, encipher_only=False, decipher_only=False,
        ), critical=True)
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ).decode()
    return key_pem, cert.public_bytes(serialization.Encoding.PEM).decode()


def void(travel_request, by=None) -> int:
    """
    Remove the signed agreements on a request, because what they cover has changed.

    Returns how many went. The requester then signs again.
    """
    from profile.audit_log import record as audit

    removed = 0
    for signature in travel_request.agreement_signatures.select_related('document'):
        document = signature.document
        document.file.delete(save=False)
        document.delete()  # the signature record goes with it
        removed += 1
    if removed:
        for copy in travel_request.documents.filter(kind=DocumentKind.RECEIPT_DATA):
            copy.file.delete(save=False)
            copy.delete()
        audit('agreement.voided', user=by, target=f'request {travel_request.pk}',
              detail='The costs or documents changed after signing, so the agreement needs signing again.')
    return removed


def is_current(signature, travel_request) -> bool:
    """True while the agreement still reads as it did when they approved it."""
    return signature.content_sha256 == digest(render(travel_request))
