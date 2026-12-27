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

LOGO_PATH = Path(__file__).resolve().parents[2] / "media" / "gantabyaa-logo.jpg"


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
            fontSize=13,
            leading=15,
            textColor=BRAND_NAVY,
            spaceAfter=1,
        ),
        "tagline": ParagraphStyle(
            f"{prefix}Tagline",
            parent=body,
            fontSize=7.5,
            leading=9,
            textColor=MUTED_COLOR,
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
            backColor=BRAND_PALE,
            borderColor=BRAND_ORANGE,
            borderWidth=0,
            borderPadding=(4, 6, 4, 6),
            spaceBefore=8,
            spaceAfter=4,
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
    logo = Image(str(LOGO_PATH), width=18 * mm, height=18 * mm, kind="proportional") if LOGO_PATH.is_file() else ""
    brand = [
        Paragraph("COOCHBEHAR TRAVELS", styles["brand"]),
        Paragraph("FIT / DOMESTIC / INTERNATIONAL / CAR RENTAL", styles["tagline"]),
        Paragraph("Your trusted travel partner since 1994", styles["tagline"]),
    ]
    return Table(
        [
            [logo, brand],
            [Paragraph(escape(title), styles["document_title"]), ""],
        ],
        colWidths=[30 * mm, 144 * mm],
        style=TableStyle([
            ("SPAN", (0, 1), (-1, 1)),
            ("BACKGROUND", (0, 1), (-1, 1), BRAND_NAVY),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ALIGN", (0, 1), (-1, 1), "CENTER"),
            ("LINEBELOW", (0, 0), (-1, 0), 1.5, BRAND_ORANGE),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, 0), 5),
            ("BOTTOMPADDING", (0, 0), (-1, 0), 5),
            ("TOPPADDING", (0, 1), (-1, 1), 6),
            ("BOTTOMPADDING", (0, 1), (-1, 1), 6),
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
        "Coochbehar Travels  |  Your trusted travel partner since 1994",
    )
    canvas.drawRightString(A4[0] - document.rightMargin, 7 * mm, f"Page {document.page}")
    canvas.restoreState()
