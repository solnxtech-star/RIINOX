"""
A purchase order as a PDF, to send to the supplier. Same look and branding as the
invoice PDF (invoice.pdf): logo, business details, lines and totals. Internal notes
are never printed.
"""

from __future__ import annotations

import io
from typing import Any

from core.applications.invoice.pdf import DARK, MUTED, RULE, SHADE, _business_lines, _logo_bytes, _text, money
from core.helper.enums import PurchaseStatusChoices
from core.helper.org_time import organization_tz


def _unit(item: Any) -> str:
    unit = getattr(item, "unit", None)
    if unit is not None:
        return getattr(unit, "display_name", "") or getattr(unit, "unit_name", "") or ""
    product = item.product
    return product.get_unit_of_measurement_display() if product is not None else ""


def _item_name(item: Any) -> str:
    name = getattr(item.product, "name", "") or ""
    if item.variant is not None:
        name = f"{name} ({item.variant.name})"
    sku = (getattr(item.variant, "sku", "") if item.variant else "") or getattr(item.product, "sku", "") or ""
    return f"{name}\n{sku}" if sku else name


def build_purchase_pdf(purchase: Any) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.lib.utils import ImageReader
    from reportlab.platypus import Image, LongTable, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    organization = purchase.organization
    currency = organization.currency or ""
    tz = organization_tz(organization)
    order_date = purchase.order_date or purchase.created_at.astimezone(tz).date()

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
        title=f"Purchase order {purchase.purchase_number}", author=organization.name,
    )
    width = A4[0] - 32 * mm
    story: list[Any] = []

    left: list[Any] = []
    logo = _logo_bytes(purchase)
    if logo:
        try:
            reader = ImageReader(io.BytesIO(logo))
            w, h = reader.getSize()
            scale = min(40 * mm / w, 18 * mm / h, 1)
            left += [Image(io.BytesIO(logo), width=w * scale, height=h * scale, hAlign="LEFT"), Spacer(1, 2 * mm)]
        except Exception:  # noqa: BLE001, S110 - not a readable image: leave it out
            pass
    left.append(Paragraph(_text(organization.name), name))
    left += [Paragraph(_text(line), small) for line in _business_lines(purchase)]

    heading = [Paragraph("PURCHASE ORDER", title)]
    if purchase.status == PurchaseStatusChoices.CANCELLED:
        heading.append(Paragraph('<font color="#B91C1C">CANCELLED</font>', right_bold))
    heading += [
        Spacer(1, 2 * mm),
        Paragraph(f"<b>No.</b> {_text(purchase.purchase_number)}", right),
        Paragraph(f"<b>Date</b> {order_date:%d %b %Y}", right),
    ]
    if purchase.delivery_date:
        heading.append(Paragraph(f"<b>Deliver by</b> {purchase.delivery_date:%d %b %Y}", right))
    header = Table([[left, heading]], colWidths=[width * 0.6, width * 0.4])
    header.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    story += [header, Spacer(1, 6 * mm)]

    vendor = purchase.vendor
    supplier = [Paragraph("SUPPLIER", small), Paragraph(_text(vendor.company_name), bold)]
    supplier += [Paragraph(_text(line), body) for line in
                 (vendor.contact_person, vendor.address, vendor.phone, vendor.email) if line]
    branch = purchase.warehouse
    deliver_to = [Paragraph("DELIVER TO", small), Paragraph(_text(branch.name), bold)]
    deliver_to += [Paragraph(_text(line), body) for line in (getattr(branch, "address", ""),
                                                             getattr(branch, "phone", "")) if line]
    parties = Table([[supplier, deliver_to]], colWidths=[width * 0.5, width * 0.5])
    parties.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    story += [parties, Spacer(1, 6 * mm)]

    rows = [[Paragraph(h, bold) for h in ("Item", "Qty", "Unit cost", "Discount", "Amount")]]
    for item in purchase.items.all():
        rows.append([
            Paragraph(_text(_item_name(item)), body),
            Paragraph(_text(f"{item.quantity_ordered} {_unit(item)}".strip()), body),
            Paragraph(money(item.purchase_cost, currency), right),
            Paragraph(money(item.discount, currency) if item.discount else "-", right),
            Paragraph(money(item.ordered_value, currency), right),
        ])
    lines = LongTable(rows, colWidths=[width * w for w in (0.38, 0.14, 0.16, 0.14, 0.18)], repeatRows=1)
    lines.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(SHADE)),
        ("LINEBELOW", (0, 0), (-1, -1), 0.4, colors.HexColor(RULE)),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    story += [lines, Spacer(1, 4 * mm)]

    totals = [("Subtotal", purchase.subtotal)]
    if purchase.discount:
        totals.append(("Discount", -purchase.discount))
    if purchase.other_costs:
        totals.append(("Other costs", purchase.other_costs))
    totals.append(("Total", purchase.ordered_value))
    summary = Table(
        [[Paragraph(label, right_bold if label == "Total" else right),
          Paragraph(money(value, currency), right_bold if label == "Total" else right)] for label, value in totals],
        colWidths=[width * 0.22, width * 0.2], hAlign="RIGHT",
    )
    summary.setStyle(TableStyle([
        ("LINEABOVE", (0, -1), (-1, -1), 0.8, colors.HexColor(DARK)),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor(SHADE)),
    ]))
    story += [summary, Spacer(1, 6 * mm)]

    if purchase.delivery_method:
        story += [Paragraph(f"<b>Delivery:</b> {_text(purchase.delivery_method)}", body), Spacer(1, 4 * mm)]
    if organization.footer_text:
        story += [Paragraph(_text(organization.footer_text), small)]

    document.build(story)
    return buffer.getvalue()


def purchase_pdf_filename(purchase: Any) -> str:
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in purchase.purchase_number)
    return f"purchase-order-{safe}.pdf"
