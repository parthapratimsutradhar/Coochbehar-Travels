from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from typing import Any
from xml.sax.saxutils import escape

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    TableStyle,
)

from app.models.quotation import Quotation
from app.services.cdn_service import upload_content_to_cdn
from app.services.pdf_theme import (
    A4_CONTENT_WIDTH,
    BRAND_NAVY,
    BRAND_PALE,
    brand_header,
    document_styles,
    document_table_style,
    draw_page_footer,
    full_width_table,
    section_header,
)


def _text(value: Any) -> str:
    return str(getattr(value, "value", value)) if value is not None else ""


def _paragraph(value: Any, style) -> Paragraph:
    return Paragraph(escape(_text(value)).replace("\n", "<br/>"), style)


def _date(value: Any) -> str:
    if isinstance(value, (datetime, date)):
        return value.strftime("%d %b %Y")
    return _text(value)[:10]


def _money(value: Any) -> str:
    return f"INR {Decimal(str(value or 0)):,.2f}"


def build_quotation_pdf(quotation: Quotation) -> bytes:
    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=16 * mm,
        leftMargin=16 * mm,
        topMargin=12 * mm,
        bottomMargin=16 * mm,
        title=f"Quotation {quotation.quotation_code}",
        author="Coochbehar Travels",
    )
    styles = document_styles("Quotation", body_size=8.5)
    customer = getattr(getattr(quotation, "customer", None), "name", None)
    travel_dates = " to ".join(
        value for value in (_date(quotation.travel_date), _date(quotation.return_date)) if value
    )

    story = [
        brand_header("CUSTOMISED TOUR PROPOSAL & ITINERARY", styles),
        Spacer(1, 4 * mm),
        _paragraph(quotation.tour_name, styles["title"]),
    ]
    if customer:
        story.append(Paragraph(f"Prepared exclusively for {escape(_text(customer))}", styles["body"]))
    story.extend([
        Spacer(1, 2 * mm),
        full_width_table(
            [
                [_paragraph("Proposal reference", styles["label"]), _paragraph(quotation.quotation_code, styles["body"])],
                [_paragraph("Travel dates", styles["label"]), _paragraph(travel_dates or "To be confirmed", styles["body"])],
                [_paragraph("Status", styles["label"]), _paragraph(quotation.status, styles["body"])],
                [_paragraph("Valid until", styles["label"]), _paragraph(_date(getattr(quotation, "valid_until", None)) or "—", styles["body"])],
            ],
            [42 * mm, 132 * mm],
            width=A4_CONTENT_WIDTH,
            style=document_table_style(label_columns=(0,)),
        ),
    ])

    story.append(section_header("DETAILED TOUR ITINERARY", styles["section"]))

    itinerary_rows = [[
        _paragraph("Day", styles["table_header"]),
        _paragraph("Date", styles["table_header"]),
        _paragraph("Plan", styles["table_header"]),
        _paragraph("Overnight", styles["table_header"]),
    ]]
    for day in quotation.itinerary:
        itinerary_rows.append([
            _paragraph(day.day_number, styles["small"]),
            _paragraph(_date(day.date), styles["small"]),
            Paragraph(
                f"<b>{escape(_text(day.title))}</b><br/>{escape(_text(day.description)).replace(chr(10), '<br/>')}",
                styles["small"],
            ),
            _paragraph(day.overnight_location, styles["small"]),
        ])
    if len(itinerary_rows) == 1:
        itinerary_rows.append([_paragraph("No itinerary supplied", styles["small"]), "", "", ""])
    story.append(full_width_table(
        itinerary_rows,
        [12 * mm, 28 * mm, 92 * mm, 42 * mm],
        width=A4_CONTENT_WIDTH,
        repeatRows=1,
        style=document_table_style(repeat_rows=1, label_columns=()),
    ))

    story.append(section_header("PACKAGE COST", styles["section"]))
    cost_rows = [[
        _paragraph("Particulars", styles["table_header"]),
        _paragraph("Quantity", styles["table_header"]),
        _paragraph("Unit price", styles["table_header"]),
        _paragraph("Total", styles["table_header"]),
    ]]
    for item in quotation.items:
        if item.hotel or item.vehicle:
            continue
        cost_rows.append([
            Paragraph(
                f"<b>{escape(_text(item.name))}</b><br/>{escape(_text(item.description))}",
                styles["small"],
            ),
            _paragraph(item.quantity, styles["small"]),
            _paragraph(_money(item.unit_price), styles["right"]),
            _paragraph(_money(item.total_price), styles["right"]),
        ])
    cost_rows.extend([
        [_paragraph("Subtotal", styles["label"]), "", "", _paragraph(_money(quotation.subtotal), styles["right"])],
        [_paragraph("Discount", styles["label"]), "", "", _paragraph(_money(quotation.discount_amount), styles["right"])],
        [_paragraph("Tax", styles["label"]), "", "", _paragraph(_money(quotation.tax_amount), styles["right"])],
        [_paragraph("TOTAL", styles["label"]), "", "", _paragraph(_money(quotation.total_amount), styles["amount"])],
    ])
    cost_table = full_width_table(
        cost_rows,
        [82 * mm, 20 * mm, 34 * mm, 38 * mm],
        width=A4_CONTENT_WIDTH,
        repeatRows=1,
        style=document_table_style(repeat_rows=1, label_columns=()),
    )
    cost_table.setStyle(TableStyle([
        ("BACKGROUND", (0, -1), (-1, -1), BRAND_PALE),
        ("LINEABOVE", (0, -1), (-1, -1), 0.8, BRAND_NAVY),
    ]))
    story.append(cost_table)

    for heading, content in (("INCLUSIONS", quotation.inclusion), ("EXCLUSIONS", quotation.exclusion), ("IMPORTANT NOTES", quotation.important_notes), ("TERMS", quotation.terms_and_conditions)):
        if content:
            story.extend([
                section_header(heading, styles["section"]),
                _paragraph(content, styles["body"]),
            ])

    document.build(story, onFirstPage=draw_page_footer, onLaterPages=draw_page_footer)
    return buffer.getvalue()


async def generate_and_upload_quotation_pdf(quotation: Quotation) -> dict[str, Any]:
    content = build_quotation_pdf(quotation)
    return await upload_content_to_cdn(
        content=content,
        filename=f"{quotation.quotation_code}.pdf",
        content_type="application/pdf",
        target_folder="temporary-uploads",
    )