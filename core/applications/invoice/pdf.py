"""
The invoice as a PDF: one fixed A4 layout carrying the business's own details.

- Logo: the branch's logo if it has one, else the organisation's. A logo that can't be
  read (missing file, storage down) is left out; the invoice is still produced.
- Business details: organisation name, then the branch's contact details where set,
  falling back to the organisation's.
- `header_text` / `footer_text` from the organisation's invoice settings.
- Customer details are the snapshot taken on the invoice, not the customer's current record.
- Drafts are marked DRAFT and voided invoices VOID, so neither can pass for a live invoice.

Uploaded document templates (HTML/DOCX files) are not rendered: rendering arbitrary
uploaded HTML on the server is a security risk. This layout is used for every organisation.

The built-in PDF fonts have no naira sign, so amounts use the currency code ("NGN 15,000.00").
"""

from __future__ import annotations

import io
import logging
from decimal import Decimal
from typing import Any
from xml.sax.saxutils import escape

from core.helper.enums import InvoiceStatusChoices
from core.helper.org_time import organization_tz

logger = logging.getLogger(__name__)

ZERO = Decimal("0.00")
MAX_LOGO_BYTES = 2 * 1024 * 1024
DARK = "#1F2937"
MUTED = "#6B7280"
RULE = "#DFE3DA"
SHADE = "#F1F3EE"


def money(value: Any, currency: str) -> str:
    return f"{currency} {Decimal(value or 0):,.2f}".strip()


def _text(value: Any) -> str:
    """Escaped for reportlab's mini-markup, line breaks kept."""
    return escape(str(value or "")).replace("\n", "<br/>")


def _logo_bytes(invoice: Any) -> bytes | None:
    for owner in (getattr(invoice, "warehouse", None), invoice.organization):
        field = getattr(owner, "logo", None)
        if not field:
            continue
        try:
            with field.open("rb") as handle:
                data = handle.read(MAX_LOGO_BYTES + 1)
            if data and len(data) <= MAX_LOGO_BYTES:
                return data
        except Exception:  # noqa: BLE001 - a missing logo never blocks the invoice
            logger.warning("invoice_pdf.logo_unreadable", extra={"invoice_id": str(invoice.pk)})
    return None


def _business_lines(invoice: Any) -> list[str]:
    organization = invoice.organization
    branch = getattr(invoice, "warehouse", None)
    address = (getattr(branch, "address", "") or "").strip() or (organization.address or "").strip()
    city_state = ", ".join(
        part for part in (getattr(branch, "city", ""), getattr(branch, "state", "") or organization.state) if part
    )
    phone = (getattr(branch, "phone", "") or "").strip() or organization.phone
    email = (getattr(branch, "email", "") or "").strip() or organization.email
    lines = [address, city_state, phone, email]
    if organization.tax_id:
        lines.append(f"TIN: {organization.tax_id}")
    return [line for line in lines if line]


def _customer_lines(invoice: Any) -> list[str]:
    lines = [invoice.customer_company_name, invoice.billing_address, invoice.customer_phone, invoice.customer_email]
    if invoice.customer_tax_id:
        lines.append(f"TIN: {invoice.customer_tax_id}")
    return [line for line in lines if line]


def _line_amount(item: Any, prices_include_tax: bool) -> Decimal:
    amount = item.quantity * item.unit_price - item.discount_amount
    return amount if prices_include_tax else amount + item.tax_amount


def build_invoice_pdf(invoice: Any) -> bytes:
    """The invoice as PDF bytes. Pass an invoice loaded with `for_detail()`."""
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.lib.utils import ImageReader
    from reportlab.platypus import Image, LongTable, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    organization = invoice.organization
    currency = invoice.currency or organization.currency or ""
    tz = organization_tz(organization)
    issued = invoice.issued_at.astimezone(tz).date() if invoice.issued_at else None

    styles = getSampleStyleSheet()
    body = styles["BodyText"].clone("body", fontSize=9, leading=12, textColor=colors.HexColor(DARK))
    small = body.clone("small", fontSize=8, leading=10, textColor=colors.HexColor(MUTED))
    bold = body.clone("bold", fontName="Helvetica-Bold")
    right = body.clone("right", alignment=TA_RIGHT)
    right_bold = right.clone("right_bold", fontName="Helvetica-Bold")
    title = body.clone("title", fontName="Helvetica-Bold", fontSize=18, leading=22, alignment=TA_RIGHT)
    name = body.clone("name", fontName="Helvetica-Bold", fontSize=13, leading=16)

    buffer = io.BytesIO()
    document = SimpleDocTemplate(
        buffer, pagesize=A4, leftMargin=16 * mm, rightMargin=16 * mm, topMargin=14 * mm, bottomMargin=16 * mm,
        title=f"Invoice {invoice.invoice_number}", author=organization.name,
    )
    width = A4[0] - 32 * mm
    story: list[Any] = []

    # Header: logo and business on the left, document title on the right.
    business = [Paragraph(_text(organization.name), name)]
    business += [Paragraph(_text(line), small) for line in _business_lines(invoice)]
    logo = _logo_bytes(invoice)
    left: list[Any] = []
    if logo:
        try:
            reader = ImageReader(io.BytesIO(logo))
            w, h = reader.getSize()
            scale = min(40 * mm / w, 18 * mm / h, 1)
            left.append(Image(io.BytesIO(logo), width=w * scale, height=h * scale, hAlign="LEFT"))
            left.append(Spacer(1, 2 * mm))
        except Exception:  # noqa: BLE001 - not a readable image: leave it out
            logger.warning("invoice_pdf.logo_invalid", extra={"invoice_id": str(invoice.pk)})
    left += business

    marker = {InvoiceStatusChoices.DRAFT: "DRAFT", InvoiceStatusChoices.CANCELLED: "VOID"}.get(invoice.status, "")
    heading = [Paragraph("INVOICE", title)]
    if marker:
        heading.append(Paragraph(f'<font color="#B91C1C">{marker}</font>', right_bold))
    heading += [
        Spacer(1, 2 * mm),
        Paragraph(f"<b>No.</b> {_text(invoice.invoice_number)}", right),
        Paragraph(f"<b>Date</b> {issued:%d %b %Y}" if issued else "<b>Date</b> not issued", right),
        Paragraph(f"<b>Due</b> {invoice.due_date:%d %b %Y}", right),
    ]
    header = Table([[left, heading]], colWidths=[width * 0.6, width * 0.4])
    header.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    story += [header, Spacer(1, 6 * mm)]

    if organization.header_text:
        story += [Paragraph(_text(organization.header_text), body), Spacer(1, 4 * mm)]

    bill_to = [Paragraph("BILL TO", small), Paragraph(_text(invoice.customer_name or "Customer"), bold)]
    bill_to += [Paragraph(_text(line), body) for line in _customer_lines(invoice)]
    story += bill_to + [Spacer(1, 6 * mm)]

    # Lines.
    rows = [[Paragraph(h, bold) for h in ("Item", "Qty", "Unit price", "Discount", "Amount")]]
    for item in invoice.items.all():
        unit = item.unit_display_name or item.get_unit_name_display()
        rows.append([
            Paragraph(_text(item.description or getattr(item.product, "name", "")), body),
            Paragraph(_text(f"{item.quantity} {unit}".strip()), body),
            Paragraph(money(item.unit_price, currency), right),
            Paragraph(money(item.discount_amount, currency) if item.discount_amount else "-", right),
            Paragraph(money(_line_amount(item, invoice.prices_include_tax), currency), right),
        ])
    lines = LongTable(rows, colWidths=[width * w for w in (0.38, 0.14, 0.16, 0.14, 0.18)], repeatRows=1)
    lines.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(SHADE)),
        ("LINEBELOW", (0, 0), (-1, -1), 0.4, colors.HexColor(RULE)),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    story += [lines, Spacer(1, 4 * mm)]

    # Totals.
    totals = [("Subtotal", invoice.subtotal)]
    if invoice.discount_amount:
        totals.append(("Discount", -invoice.discount_amount))
    if invoice.tax_amount:
        label = "Tax (included)" if invoice.prices_include_tax else "Tax"
        totals.append((label, invoice.tax_amount))
    totals.append(("Total", invoice.total))
    if invoice.amount_paid:
        totals.append(("Paid", -invoice.amount_paid))
    if invoice.credited_amount:
        totals.append(("Credit notes", -invoice.credited_amount))
    balance = max(invoice.balance_due, ZERO)
    totals.append(("Balance due", balance))
    total_rows = [
        [Paragraph(label, right_bold if label in ("Total", "Balance due") else right),
         Paragraph(money(value, currency), right_bold if label in ("Total", "Balance due") else right)]
        for label, value in totals
    ]
    summary = Table(total_rows, colWidths=[width * 0.22, width * 0.2], hAlign="RIGHT")
    summary.setStyle(TableStyle([
        ("LINEABOVE", (0, -1), (-1, -1), 0.8, colors.HexColor(DARK)),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor(SHADE)),
    ]))
    story += [summary, Spacer(1, 6 * mm)]

    if invoice.notes:
        story += [Paragraph("NOTES", small), Paragraph(_text(invoice.notes), body), Spacer(1, 4 * mm)]
    if organization.footer_text:
        story += [Paragraph(_text(organization.footer_text), small)]

    document.build(story)
    return buffer.getvalue()


def pdf_filename(invoice: Any) -> str:
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in invoice.invoice_number)
    return f"invoice-{safe}.pdf"
