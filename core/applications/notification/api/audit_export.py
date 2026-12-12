"""Audit log exports: Excel (.xlsx) and PDF, built in memory from rows already prepared by the view."""

from __future__ import annotations

import io
from datetime import datetime
from typing import Any

# A copy for an auditor or the owner's records, built in the request: keep it bounded.
MAX_EXPORT_ROWS = 5000

HEADERS = ("Date and time", "User", "Role", "Module", "Action", "Description", "IP address", "Device")


def _when(row: dict[str, Any]) -> str:
    return datetime.fromisoformat(row["occurred_at"]).strftime("%d %b %Y, %H:%M")


def _cells(row: dict[str, Any]) -> list[str]:
    actor = row["actor"]
    user = actor["name"] + (f" ({actor['email']})" if actor.get("email") else "")
    return [
        _when(row), user, actor.get("role") or "", row["module_label"], row["action_label"],
        row["message"], row.get("ip_address") or "", row.get("device") or "",
    ]


def _period(title: dict[str, Any]) -> str:
    start, end = title.get("start"), title.get("end")
    if start and end:
        return f"{start:%d %b %Y} to {end:%d %b %Y}"
    if start:
        return f"From {start:%d %b %Y}"
    if end:
        return f"Up to {end:%d %b %Y}"
    return "All dates"


def _subtitle(title: dict[str, Any]) -> str:
    return (f"{_period(title)} · {title['count']:,} events · Exported {title['generated_on']:%d %b %Y} "
            f"by {title['generated_by']}")


def build_xlsx(rows: list[dict[str, Any]], title: dict[str, Any]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment
    from openpyxl.styles import Font
    from openpyxl.styles import PatternFill

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Audit log"
    sheet.append([f"Audit log: {title['organization']}"])
    sheet["A1"].font = Font(bold=True, size=14)
    sheet.append([_subtitle(title)])
    sheet.append([])
    sheet.append(list(HEADERS))
    header_row = sheet.max_row
    for cell in sheet[header_row]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="F1F3EE")
    for row in rows:
        sheet.append(_cells(row))
    for column, width in zip("ABCDEFGH", (19, 34, 16, 20, 26, 60, 16, 20), strict=True):
        sheet.column_dimensions[column].width = width
    for line in sheet.iter_rows(min_row=header_row + 1):
        line[5].alignment = Alignment(wrap_text=True, vertical="top")
    sheet.freeze_panes = sheet.cell(row=header_row + 1, column=1)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def build_pdf(rows: list[dict[str, Any]], title: dict[str, Any]) -> bytes:
    from xml.sax.saxutils import escape

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.pagesizes import landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import LongTable
    from reportlab.platypus import Paragraph
    from reportlab.platypus import SimpleDocTemplate
    from reportlab.platypus import Spacer
    from reportlab.platypus import TableStyle

    styles = getSampleStyleSheet()
    cell = styles["BodyText"].clone("cell", fontSize=7.5, leading=9)
    head = cell.clone("head", fontName="Helvetica-Bold")

    buffer = io.BytesIO()
    document = SimpleDocTemplate(
        buffer, pagesize=landscape(A4), leftMargin=10 * mm, rightMargin=10 * mm,
        topMargin=12 * mm, bottomMargin=12 * mm, title=f"Audit log: {title['organization']}",
    )
    story = [
        Paragraph(escape(f"Audit log: {title['organization']}"), styles["Title"]),
        Paragraph(escape(_subtitle(title)), styles["Normal"]),
        Spacer(1, 4 * mm),
    ]
    data = [[Paragraph(h, head) for h in HEADERS]]
    # The built-in PDF font has no naira sign: write it as "NGN ".
    data += [[Paragraph(escape(value.replace("₦", "NGN ")), cell) for value in _cells(row)] for row in rows]
    if not rows:
        data.append([Paragraph("No events match these filters.", cell)] + [""] * (len(HEADERS) - 1))
    widths = [27, 45, 22, 22, 30, 88, 22, 21]
    table = LongTable(data, colWidths=[w * mm for w in widths], repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F1F3EE")),
        ("LINEBELOW", (0, 0), (-1, 0), 0.6, colors.HexColor("#DFE3DA")),
        ("LINEBELOW", (0, 1), (-1, -1), 0.3, colors.HexColor("#DFE3DA")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    story.append(table)
    document.build(story)
    return buffer.getvalue()
