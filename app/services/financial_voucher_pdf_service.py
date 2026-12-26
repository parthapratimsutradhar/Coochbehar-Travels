from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from typing import Any
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(getattr(value, "value", value))


def _money(value: Any) -> str:
    return f"{Decimal(str(value or 0)):,.2f}"


def _date(value: Any) -> str:
    if isinstance(value, (datetime, date)):
        return value.strftime("%d %b %Y")
    return _text(value) or "—"


def _paragraph(value: Any, style: ParagraphStyle) -> Paragraph:
    return Paragraph(escape(_text(value) or "-"), style)


def build_financial_voucher_pdf(transaction: Any) -> bytes:
    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=18 * mm,
        leftMargin=18 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title=f"Financial Voucher {transaction.transaction_code}",
        author="Coochbehar Travels",
    )
    styles = getSampleStyleSheet()
    title = ParagraphStyle(
        "FinancialVoucherTitle",
        parent=styles["Title"],
        alignment=TA_CENTER,
        textColor=colors.HexColor("#16324F"),
        fontSize=16,
        leading=20,
    )
    heading = ParagraphStyle(
        "FinancialVoucherHeading",
        parent=styles["Heading3"],
        textColor=colors.HexColor("#16324F"),
        fontSize=10,
        leading=12,
    )
    body = ParagraphStyle("FinancialVoucherBody", parent=styles["BodyText"], fontSize=9, leading=12)
    right = ParagraphStyle(
        "FinancialVoucherAmount",
        parent=body,
        alignment=TA_RIGHT,
        fontSize=11,
        textColor=colors.HexColor("#16324F"),
    )

    is_expense = _text(transaction.transaction_type).upper() == "EXPENSE"
    title_text = "EXPENSE VOUCHER" if is_expense else "INCOME VOUCHER"
    customer = getattr(transaction, "customer", None)
    vendor = getattr(transaction, "vendor", None)
    hotel = getattr(transaction, "hotel", None)
    vehicle = getattr(transaction, "vehicle", None)
    booking = getattr(transaction, "booking", None)
    approval_status = _text(getattr(transaction, "expense_approval_status", None))
    approval_name = getattr(getattr(transaction, "approved_by_account", None), "name", None)
    if is_expense and not approval_status:
        approval_status = "APPROVED (LEGACY RECORD)"

    details = [
        ("Voucher number", transaction.transaction_code),
        ("Transaction date", _date(getattr(transaction, "transaction_date", None))),
        ("Expense type" if is_expense else "Income category", _text(getattr(transaction, "expense_type", None) or getattr(transaction, "category", None)).replace("_", " ").title()),
        ("Booking", getattr(booking, "booking_code", None)),
        ("Customer", getattr(customer, "name", None)),
        ("Vendor", getattr(vendor, "name", None)),
        ("Hotel", getattr(hotel, "name", None)),
        ("Vehicle", getattr(vehicle, "name", None)),
        ("Payment method", _text(getattr(transaction, "payment_method", None)).replace("_", " ").title()),
        ("Transaction status", _text(getattr(transaction, "status", None))),
    ]
    if is_expense:
        details.extend([
            ("Admin approval", approval_status.replace("_", " ").title()),
            ("Approved by", approval_name or ("Existing approved expense" if approval_status.startswith("APPROVED") else None)),
            ("Approved on", _date(getattr(transaction, "approved_at", None)) if getattr(transaction, "approved_at", None) else None),
        ])

    table_rows = [[_paragraph(label, heading), _paragraph(value, body)] for label, value in details]
    detail_table = Table(
        table_rows,
        colWidths=[55 * mm, 115 * mm],
        style=TableStyle([
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#AAB7C4")),
            ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#EAF1F7")),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("PADDING", (0, 0), (-1, -1), 7),
        ]),
    )
    amount = f"{_text(getattr(transaction, 'currency', None) or 'INR')} {_money(getattr(transaction, 'amount', 0))}"
    signature_rows = [
        [_paragraph("Prepared by", body), _paragraph("Checked and approved by", body), _paragraph("Authorized signature", body)],
        [_paragraph(getattr(getattr(transaction, "created_by_account", None), "name", None), body),
         _paragraph(approval_name if is_expense else "", body),
         Paragraph("<br/><br/>________________________", body)],
    ]
    signature_table = Table(
        signature_rows,
        colWidths=[56 * mm, 56 * mm, 58 * mm],
        style=TableStyle([
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#AAB7C4")),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EAF1F7")),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("PADDING", (0, 0), (-1, -1), 7),
            ("ALIGN", (0, 1), (-1, -1), "CENTER"),
        ]),
    )
    story = [
        Paragraph("COOCHBEHAR TRAVELS", title),
        Paragraph(title_text, title),
        Spacer(1, 6 * mm),
        detail_table,
        Spacer(1, 5 * mm),
        Table(
            [[_paragraph("Description", heading), _paragraph(getattr(transaction, "description", None), body)],
             [_paragraph("Reference", heading), _paragraph(getattr(transaction, "reference", None), body)]],
            colWidths=[55 * mm, 115 * mm],
            style=TableStyle([
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#AAB7C4")),
                ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#EAF1F7")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("PADDING", (0, 0), (-1, -1), 7),
            ]),
        ),
        Spacer(1, 5 * mm),
        Table(
            [[_paragraph("Amount", heading), Paragraph(amount, right)]],
            colWidths=[55 * mm, 115 * mm],
            style=TableStyle([
                ("BOX", (0, 0), (-1, -1), 0.8, colors.HexColor("#16324F")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("PADDING", (0, 0), (-1, -1), 8),
            ]),
        ),
        Spacer(1, 24 * mm),
        signature_table,
    ]
    document.build(story)
    return buffer.getvalue()
