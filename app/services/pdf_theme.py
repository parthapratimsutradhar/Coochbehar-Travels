from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Image, Paragraph, Table, TableStyle

BRAND_NAVY = colors.HexColor("#07377E")
BRAND_DEEP = colors.HexColor("#0A275C")
BRAND_ORANGE = colors.HexColor("#F47A14")
BRAND_PALE = colors.HexColor("#DCECF9")
PAGE_TINT = colors.HexColor("#F2F7FC")
TEXT_COLOR = colors.HexColor("#162B44")
MUTED_COLOR = colors.HexColor("#62788D")
BORDER_COLOR = colors.HexColor("#8DA5BD")
A4_CONTENT_WIDTH = A4[0] - (32 * mm)

COOCHBEHAR_LOGO_PATH = Path(__file__).resolve().parents[2] / "media" / "coochbehar-travel-logo.png"
GANTABYAA_LOGO_PATH = Path(__file__).resolve().parents[2] / "media" / "gantabyaa-logo.jpg"


def _scaled_column_widths(column_widths: list[float], width: float) -> list[float]:
    total_width = sum(column_widths)
    if total_width <= 0:
        raise ValueError("PDF table column widths must have a positive total width.")
    scale = width / total_width
    return [column_width * scale for column_width in column_widths]


def full_width_table(
    data: list[list],
    column_widths: list[float],
    width: float = A4_CONTENT_WIDTH,
    **kwargs,
) -> Table:
    return Table(
        data,
        colWidths=_scaled_column_widths(column_widths, width),
        hAlign="LEFT",
        **kwargs,
    )


def section_header(title: str, style: ParagraphStyle, width: float = A4_CONTENT_WIDTH) -> Table:
    text_style = ParagraphStyle(
        f"{style.name}Text",
        parent=style,
        backColor=None,
        borderColor=None,
        borderWidth=0,
        borderPadding=0,
        spaceBefore=0,
        spaceAfter=0,
    )
    header = full_width_table(
        [[Paragraph(escape(title), text_style)]],
        [width],
        width=width,
        style=TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), BRAND_PALE),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]),
    )
    header.spaceBefore = style.spaceBefore
    header.spaceAfter = style.spaceAfter
    return header


def document_styles(prefix: str, body_size: float = 8.5) -> dict[str, ParagraphStyle]:
    sample = getSampleStyleSheet()
    body = ParagraphStyle(
        f"{prefix}Body",
        parent=sample["BodyText"],
        fontName="Helvetica",
        fontSize=body_size,
        leading=body_size * 1.35,
        textColor=TEXT_COLOR,
    )
    return {
        "brand": ParagraphStyle(
            f"{prefix}Brand",
            parent=sample["Heading2"],
            fontName="Helvetica-Bold",
            fontSize=20,
            leading=23,
            alignment=TA_CENTER,
            textColor=BRAND_NAVY,
            spaceAfter=1,
        ),
        "tagline": ParagraphStyle(
            f"{prefix}Tagline",
            parent=body,
            fontSize=7.5,
            leading=9,
            textColor=MUTED_COLOR,
            alignment=TA_CENTER,
        ),
        "categories": ParagraphStyle(
            f"{prefix}Categories",
            parent=body,
            fontName="Helvetica-Bold",
            fontSize=7.3,
            leading=9,
            alignment=TA_CENTER,
            textColor=BRAND_NAVY,
        ),
        "contact": ParagraphStyle(
            f"{prefix}Contact",
            parent=body,
            fontSize=6.5,
            leading=8,
            alignment=TA_CENTER,
            textColor=BRAND_DEEP,
        ),
        "contact_label": ParagraphStyle(
            f"{prefix}ContactLabel",
            parent=body,
            fontName="Helvetica-Bold",
            fontSize=5.8,
            leading=7,
            alignment=TA_CENTER,
            textColor=BRAND_ORANGE,
        ),
        "document_title": ParagraphStyle(
            f"{prefix}DocumentTitle",
            parent=sample["Heading2"],
            fontName="Helvetica-Bold",
            fontSize=10,
            leading=12,
            alignment=TA_CENTER,
            textColor=colors.white,
        ),
        "title": ParagraphStyle(
            f"{prefix}Title",
            parent=sample["Title"],
            fontName="Helvetica-Bold",
            fontSize=18,
            leading=22,
            textColor=BRAND_NAVY,
            spaceAfter=3,
        ),
        "section": ParagraphStyle(
            f"{prefix}Section",
            parent=sample["Heading3"],
            fontName="Helvetica-Bold",
            fontSize=9,
            leading=11,
            textColor=BRAND_DEEP,
            borderColor=None,
            borderWidth=0,
            borderPadding=0,
            spaceBefore=12,
            spaceAfter=3 * mm,
        ),
        "body": body,
        "small": ParagraphStyle(
            f"{prefix}Small",
            parent=body,
            fontSize=7.8,
            leading=10,
        ),
        "label": ParagraphStyle(
            f"{prefix}Label",
            parent=body,
            fontName="Helvetica-Bold",
            textColor=BRAND_DEEP,
        ),
        "table_header": ParagraphStyle(
            f"{prefix}TableHeader",
            parent=body,
            fontName="Helvetica-Bold",
            fontSize=7.8,
            leading=9.5,
            textColor=BRAND_DEEP,
        ),
        "right": ParagraphStyle(
            f"{prefix}Right",
            parent=body,
            alignment=TA_RIGHT,
        ),
        "amount": ParagraphStyle(
            f"{prefix}Amount",
            parent=body,
            fontName="Helvetica-Bold",
            fontSize=11,
            leading=14,
            alignment=TA_RIGHT,
            textColor=BRAND_NAVY,
        ),
    }


def brand_header(title: str, styles: dict[str, ParagraphStyle]) -> Table:
    logo_column_widths = _scaled_column_widths([37 * mm, 100 * mm, 37 * mm], A4_CONTENT_WIDTH)
    contact_column_widths = _scaled_column_widths([48 * mm, 34 * mm, 56 * mm, 36 * mm], A4_CONTENT_WIDTH)
    coochbehar_logo = Image(
        str(COOCHBEHAR_LOGO_PATH),
        width=31 * mm,
        height=31 * mm,
        kind="proportional",
    )
    gantabyaa_logo = Image(
        str(GANTABYAA_LOGO_PATH),
        width=31 * mm,
        height=31 * mm,
        kind="proportional",
    )
    brand = Table(
        [
            [Paragraph(
                '<font color="#07377E">COOCHBEHAR</font> '
                '<font color="#F47A14">TRAVELS</font>',
                styles["brand"],
            )],
            [Paragraph("Your trusted travel partner since 1994.", styles["tagline"])],
            [Paragraph(
                "DOMESTIC TOURS  |  INTERNATIONAL TOURS  |  CUSTOMISED TOURS",
                styles["categories"],
            )],
        ],
        colWidths=[logo_column_widths[1]],
        style=TableStyle([
            ("BACKGROUND", (0, 2), (-1, 2), BRAND_PALE),
            ("BOX", (0, 2), (-1, 2), 0.6, colors.HexColor("#9BC8E8")),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, 0), 2),
            ("BOTTOMPADDING", (0, 0), (-1, 0), 1),
            ("TOPPADDING", (0, 1), (-1, 1), 0),
            ("BOTTOMPADDING", (0, 1), (-1, 1), 4),
            ("TOPPADDING", (0, 2), (-1, 2), 4),
            ("BOTTOMPADDING", (0, 2), (-1, 2), 4),
        ]),
    )
    contact_cells = [
        ("PHONE", "99322 04885 / 77974 73127"),
        ("WEBSITE", "www.gantabyaa.com"),
        ("EMAIL", "coochbehartravels2014@gmail.com"),
        ("EMAIL", "info@gantabyaa.com"),
    ]
    contact = Table(
        [[
            [
                Paragraph(label, styles["contact_label"]),
                Paragraph(value, styles["contact"]),
            ]
            for label, value in contact_cells
        ]],
        colWidths=contact_column_widths,
        style=TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LINEBEFORE", (1, 0), (-1, -1), 0.6, BRAND_PALE),
            ("LEFTPADDING", (0, 0), (-1, -1), 2),
            ("RIGHTPADDING", (0, 0), (-1, -1), 2),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]),
    )
    return Table(
        [
            [coochbehar_logo, brand, gantabyaa_logo],
            [contact, "", ""],
            [Paragraph(escape(title), styles["document_title"]), "", ""],
        ],
        colWidths=logo_column_widths,
        style=TableStyle([
            ("SPAN", (0, 1), (-1, 1)),
            ("SPAN", (0, 2), (-1, 2)),
            ("BACKGROUND", (0, 0), (-1, 0), colors.white),
            ("BACKGROUND", (0, 2), (-1, 2), BRAND_NAVY),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ALIGN", (0, 0), (-1, 0), "CENTER"),
            ("ALIGN", (0, 1), (-1, -1), "CENTER"),
            ("LINEBELOW", (0, 0), (-1, 0), 1.2, BRAND_ORANGE),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, 0), 2),
            ("BOTTOMPADDING", (0, 0), (-1, 0), 2),
            ("TOPPADDING", (0, 1), (-1, 1), 0),
            ("BOTTOMPADDING", (0, 1), (-1, 1), 0),
            ("TOPPADDING", (0, 2), (-1, 2), 5),
            ("BOTTOMPADDING", (0, 2), (-1, 2), 5),
        ]),
        hAlign="LEFT",
    )


def document_table_style(
    repeat_rows: int = 0,
    label_columns: tuple[int, ...] = (0,),
) -> TableStyle:
    commands = [
        ("GRID", (0, 0), (-1, -1), 0.35, BORDER_COLOR),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]
    if repeat_rows:
        commands.extend([
            ("BACKGROUND", (0, 0), (-1, repeat_rows - 1), BRAND_PALE),
            ("TEXTCOLOR", (0, 0), (-1, repeat_rows - 1), BRAND_DEEP),
            ("LINEBELOW", (0, repeat_rows - 1), (-1, repeat_rows - 1), 0.8, BRAND_NAVY),
        ])
    else:
        for column in label_columns:
            commands.append(("BACKGROUND", (column, 0), (column, -1), PAGE_TINT))
    return TableStyle(commands)


def draw_page_footer(canvas, document) -> None:
    canvas.saveState()
    canvas.setStrokeColor(BORDER_COLOR)
    canvas.setLineWidth(0.45)
    canvas.line(document.leftMargin, 11 * mm, A4[0] - document.rightMargin, 11 * mm)
    canvas.setFillColor(MUTED_COLOR)
    canvas.setFont("Helvetica", 7)
    canvas.drawString(
        document.leftMargin,
        7 * mm,
        "COOCHBEHAR TRAVELS  |  Your trusted travel partner since 1994",
    )
    canvas.drawRightString(A4[0] - document.rightMargin, 7 * mm, f"Page {document.page}")
    canvas.restoreState()
