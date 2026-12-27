from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from typing import Any
from xml.sax.saxutils import escape

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.models.booking import Booking
from app.services.cdn_service import upload_content_to_cdn
from app.services.pdf_theme import (
    A4_CONTENT_WIDTH,
    BRAND_NAVY,
    BRAND_ORANGE,
    BRAND_PALE,
    brand_header,
    document_styles,
    document_table_style,
    draw_page_footer,
    full_width_table,
    section_header,
)


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(getattr(value, "value", value))


def _paragraph(value: Any, style: ParagraphStyle) -> Paragraph:
    return Paragraph(escape(_text(value)).replace("\n", "<br/>"), style)


def _date(value: Any) -> str:
    if isinstance(value, (datetime, date)):
        return value.strftime("%d %b %Y")
    return _text(value)[:10]


def _money(value: Any) -> str:
    if value is None:
        return ""
    return f"{Decimal(str(value)):,.2f}"


def _number_words(number: int) -> str:
    units = (
        "Zero", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine",
        "Ten", "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen", "Sixteen",
        "Seventeen", "Eighteen", "Nineteen",
    )
    tens = ("", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety")

    def under_thousand(value: int) -> str:
        words = []
        if value >= 1000:
            words.extend((under_thousand(value // 1000), "Thousand"))
            value %= 1000
        if value >= 100:
            words.extend((units[value // 100], "Hundred"))
            value %= 100
        if value >= 20:
            words.append(tens[value // 10])
            value %= 10
        if value:
            words.append(units[value])
        return " ".join(words)

    if number == 0:
        return units[0]
    parts = []
    for divisor, label in ((10000000, "Crore"), (100000, "Lakh"), (1000, "Thousand"), (1, "")):
        group, number = divmod(number, divisor)
        if group:
            parts.append(under_thousand(group))
            if label:
                parts.append(label)
    return " ".join(parts)


def _amount_in_words(value: Any) -> str:
    if value is None:
        return ""
    amount = Decimal(str(value)).quantize(Decimal("0.01"))
    rupees = int(amount)
    paise = int((amount - rupees) * 100)
    result = f"{_number_words(rupees)} Rupees"
    if paise:
        result += f" and {_number_words(paise)} Paise"
    return result + " Only"


def _styles():
    styles = document_styles("Booking", body_size=8.5)
    return (
        styles,
        styles["title"],
        styles["section"],
        styles["body"],
        styles["small"],
        styles["right"],
    )


def _table(rows: list[list[Any]], widths: list[float], repeat_rows: int = 0) -> Table:
    return full_width_table(
        rows,
        widths,
        width=A4_CONTENT_WIDTH,
        repeatRows=repeat_rows,
        style=document_table_style(repeat_rows=repeat_rows),
    )


def _voucher_header(title: str, _title_style: ParagraphStyle, _body_style: ParagraphStyle) -> Table:
    return brand_header(title, document_styles("Voucher"))


def _voucher_label_rows(
    pairs: list[tuple[str, Any]],
    label_style: ParagraphStyle,
    value_style: ParagraphStyle,
) -> list[list[Any]]:
    return [
        [_paragraph(label, label_style), _paragraph(value if value not in (None, "") else "-", value_style)]
        for label, value in pairs
    ]


def _party_count(booking: Booking) -> int:
    count = sum(
        getattr(booking, field, 0) or 0
        for field in ("adult_count", "child_count", "senior_count")
    )
    return count or len(getattr(booking, "travellers", []) or [])


def _guest_name(booking: Booking) -> str:
    customer = getattr(booking, "customer", None)
    if customer and getattr(customer, "name", None):
        return customer.name
    travellers = getattr(booking, "travellers", []) or []
    return getattr(travellers[0], "full_name", "") if travellers else ""


def _guest_contact(booking: Booking) -> str:
    customer = getattr(booking, "customer", None)
    if customer and getattr(customer, "mobile", None):
        return customer.mobile
    travellers = getattr(booking, "travellers", []) or []
    return getattr(travellers[0], "mobile", "") if travellers else ""


def _package_details(booking: Booking, voucher_type: str) -> str:
    booking_type = _text(getattr(booking, "booking_type", "")).replace("_", " ").title()
    package = getattr(booking, "package", None)
    package_name = getattr(package, "title", "") if package else ""
    voucher_label = "Car Rental" if voucher_type == "vehicle" else "FIT"
    details = [voucher_label, booking_type, package_name]
    return " / ".join(part for part in details if part)


def _hotel_items(booking: Booking) -> list[Any]:
    return [item for item in (getattr(booking, "trip_items", []) or []) if getattr(item, "hotel", None)]


def _vehicle_items(booking: Booking) -> list[Any]:
    return [item for item in (getattr(booking, "trip_items", []) or []) if getattr(item, "vehicle", None)]


def _voucher_balance(items: list[Any]) -> Decimal:
    return sum(
        (Decimal(str(getattr(item, "total_price", 0) or 0)) for item in items),
        Decimal(0),
    )


def _voucher_payer(booking: Booking, items: list[Any], field: str) -> str:
    payers = []
    traveller_name = _guest_name(booking)
    for item in items:
        detail = getattr(item, field)
        payer = traveller_name if getattr(detail, "paid_by_traveller", True) else "Company"
        if payer not in payers:
            payers.append(payer)
    return " / ".join(payers)


def _hotel_voucher_elements(
    booking: Booking,
    section: ParagraphStyle,
    body: ParagraphStyle,
    small: ParagraphStyle,
    standalone: bool = False,
) -> list[Any]:
    items = _hotel_items(booking)
    if not items:
        return []

    elements: list[Any] = []
    if standalone:
        _, title_style, _, body_style, _, _ = _styles()
        elements.extend([
            _voucher_header("FIT HOTEL CONFIRMATION VOUCHER", title_style, body_style),
            Spacer(1, 4 * mm),
        ])
    else:
        elements.append(section_header("FIT HOTEL CONFIRMATION VOUCHER", section))
    elements.extend([
        _table(
            _voucher_label_rows([
                ("Package details", _package_details(booking, "hotel")),
                ("Booking date", _date(getattr(booking, "created_at", None))),
            ], small, body),
            [52 * mm, 122 * mm],
        ),
        section_header("TOURIST DETAILS", section),
        _table(
            _voucher_label_rows([
                ("Booking in the name of", _guest_name(booking)),
                ("Tourist contact number", _guest_contact(booking)),
                ("No. of persons", f"{_party_count(booking)} PAX"),
                ("Tour coordinator", getattr(getattr(booking, "sales_account", None), "name", "")),
                ("Coordinator contact", getattr(getattr(booking, "sales_account", None), "mobile", "")),
            ], small, body),
            [52 * mm, 122 * mm],
        ),
    ])

    for index, item in enumerate(items, start=1):
        hotel = item.hotel
        master = getattr(hotel, "hotel", None)
        destination = getattr(master, "destination_ref", None) if master else None
        room_type = _text(getattr(hotel, "room_type", None)).replace("_", " ").title()
        room_details = f"{getattr(hotel, 'room_count', 1)} room(s)"
        if room_type:
            room_details += f" - {room_type}"
        elements.extend([
            section_header("HOTEL BOOKING DETAILS" if len(items) == 1 else f"HOTEL BOOKING DETAILS {index}", section),
            _table(
                [
                    [_paragraph("Hotel name", small), _paragraph(getattr(hotel, "hotel_name", "") or getattr(master, "name", ""), body)],
                    [_paragraph("Place", small), _paragraph(getattr(hotel, "place", None) or getattr(destination, "name", ""), body)],
                    [_paragraph("Address", small), _paragraph(getattr(hotel, "address", None) or getattr(master, "address", ""), body)],
                    [_paragraph("Check-in date", small), _paragraph(_date(getattr(hotel, "check_in", None)), body)],
                    [_paragraph("Check-out date", small), _paragraph(_date(getattr(hotel, "check_out", None)), body)],
                    [_paragraph("Room details", small), _paragraph(room_details, body)],
                    [_paragraph("Contact person", small), _paragraph(getattr(hotel, "contact_person", ""), body)],
                    [_paragraph("Contact number", small), _paragraph(getattr(hotel, "contact_number", ""), body)],
                    [_paragraph("Balance payment", small), _paragraph(f"Rs {_money(item.total_price)}/-", body)],
                ],
                [52 * mm, 122 * mm],
            ),
        ])

    amount = _voucher_balance(items)
    elements.extend([
        section_header("BALANCE PAYMENT DETAILS", section),
        _table(
            _voucher_label_rows([
                ("Balance payment", f"Rs {_money(amount)}/-" if amount is not None else ""),
                ("Balance payment in words", _amount_in_words(amount)),
                ("Balance payment to be paid by", _voucher_payer(booking, items, "hotel")),
            ], small, body),
            [52 * mm, 122 * mm],
        ),
        Spacer(1, 9 * mm),
        _signature_table(small),
    ])
    return elements


def _vehicle_voucher_elements(
    booking: Booking,
    section: ParagraphStyle,
    body: ParagraphStyle,
    small: ParagraphStyle,
    standalone: bool = False,
) -> list[Any]:
    items = _vehicle_items(booking)
    if not items:
        return []

    elements: list[Any] = []
    if standalone:
        _, title_style, _, body_style, _, _ = _styles()
        elements.extend([
            _voucher_header("FIT VEHICLE CONFIRMATION VOUCHER", title_style, body_style),
            Spacer(1, 4 * mm),
        ])
    else:
        elements.append(section_header("FIT VEHICLE CONFIRMATION VOUCHER", section))
    coordinator = getattr(booking, "sales_account", None)
    elements.extend([
        _table(
            _voucher_label_rows([
                ("Package details", _package_details(booking, "vehicle")),
                ("Booking date", _date(getattr(booking, "created_at", None))),
            ], small, body),
            [52 * mm, 122 * mm],
        ),
        section_header("TOURIST DETAILS", section),
        _table(
            _voucher_label_rows([
                ("Booking in the name of", _guest_name(booking)),
                ("Tourist contact number", _guest_contact(booking)),
                ("No. of persons", f"{_party_count(booking)} PAX"),
                ("Tour coordinator", getattr(coordinator, "name", "")),
                ("Coordinator contact", getattr(coordinator, "mobile", "")),
            ], small, body),
            [52 * mm, 122 * mm],
        ),
    ])
    for index, item in enumerate(items, start=1):
        vehicle = item.vehicle
        master = getattr(vehicle, "vehicle", None)
        vehicle_name = getattr(vehicle, "vehicle_name", "") or getattr(master, "name", "")
        vehicle_type = _text(getattr(vehicle, "vehicle_type", None) or getattr(master, "vehicle_type", None))
        elements.extend([
            section_header("BOOKING DETAILS" if len(items) == 1 else f"BOOKING DETAILS {index}", section),
            _table(
                [
                    [_paragraph("Pick up", small), _paragraph(getattr(vehicle, "pickup_location", ""), body), _paragraph("Pick up date", small), _paragraph(_date(getattr(vehicle, "start_date", None)), body)],
                    [_paragraph("Drop at", small), _paragraph(getattr(vehicle, "drop_location", ""), body), _paragraph("Drop date", small), _paragraph(_date(getattr(vehicle, "end_date", None)), body)],
                    [_paragraph("Vehicle owner", small), _paragraph(getattr(vehicle, "owner_name", ""), body), _paragraph("Owner contact", small), _paragraph(getattr(vehicle, "owner_contact", ""), body)],
                    [_paragraph("Driver name", small), _paragraph(getattr(vehicle, "driver_name", ""), body), _paragraph("Driver contact", small), _paragraph(getattr(vehicle, "driver_contact", ""), body)],
                    [_paragraph("Vehicle", small), _paragraph(vehicle_name, body), _paragraph("Vehicle type", small), _paragraph(vehicle_type, body)],
                    [_paragraph("Car number", small), _paragraph(getattr(vehicle, "registration_number", None) or getattr(master, "registration_number", ""), body), "", ""],
                    [_paragraph("Balance payment", small), _paragraph(f"Rs {_money(item.total_price)}/-", body), "", ""],
                ],
                [36 * mm, 51 * mm, 36 * mm, 51 * mm],
            ),
        ])
    itinerary = getattr(booking, "trip_itinerary", []) or []
    if itinerary:
        itinerary_rows = [[_paragraph("Day", small), _paragraph("Date", small), _paragraph("Plan", small)]]
        for day in itinerary:
            plan = _text(getattr(day, "title", ""))
            description = _text(getattr(day, "description", ""))
            if description:
                plan = f"{plan}\n{description}"
            itinerary_rows.append([
                _paragraph(getattr(day, "day_number", ""), small),
                _paragraph(_date(getattr(day, "date", None)), small),
                _paragraph(plan, small),
            ])
        elements.extend([
            section_header("PLANNED ITINERARY", section),
            _table(itinerary_rows, [18 * mm, 35 * mm, 121 * mm], repeat_rows=1),
        ])

    amount = _voucher_balance(items)
    elements.extend([
        section_header("PAYMENT DETAILS", section),
        _table(
            _voucher_label_rows([
                ("Balance payment", f"Rs {_money(amount)}/-" if amount is not None else ""),
                ("Balance payment in words", _amount_in_words(amount)),
                ("Payment to be released by", _voucher_payer(booking, items, "vehicle")),
            ], small, body),
            [52 * mm, 122 * mm],
        ),
        Spacer(1, 9 * mm),
        _signature_table(small),
    ])
    return elements


def _signature_table(style: ParagraphStyle) -> Table:
    return full_width_table(
        [[_paragraph("SIGNATURE OF CUSTOMER", style), _paragraph("SIGNATURE OF AUTHORITY", style)]],
        [87 * mm, 87 * mm],
        width=A4_CONTENT_WIDTH,
        style=TableStyle([
            ("LINEABOVE", (0, 0), (0, 0), 0.8, BRAND_ORANGE),
            ("LINEABOVE", (1, 0), (1, 0), 0.8, BRAND_ORANGE),
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
        ]),
    )


def build_booking_voucher_pdf(booking: Booking, voucher_type: str) -> bytes:
    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=16 * mm,
        leftMargin=16 * mm,
        topMargin=12 * mm,
        bottomMargin=14 * mm,
        title=f"{voucher_type.title()} voucher {booking.booking_code}",
        author="Coochbehar Travels",
    )
    _, _, section, body, small, _ = _styles()
    if voucher_type == "hotel":
        story = _hotel_voucher_elements(booking, section, body, small, standalone=True)
    elif voucher_type == "vehicle":
        story = _vehicle_voucher_elements(booking, section, body, small, standalone=True)
    else:
        raise ValueError(f"Unsupported booking voucher type: {voucher_type}")
    if not story:
        raise ValueError(f"No {voucher_type} voucher details found for this booking.")
    document.build(story, onFirstPage=draw_page_footer, onLaterPages=draw_page_footer)
    return buffer.getvalue()


def build_booking_pdf(booking: Booking) -> bytes:
    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=16 * mm,
        leftMargin=16 * mm,
        topMargin=14 * mm,
        bottomMargin=16 * mm,
        title=f"Booking {booking.booking_code}",
        author="Coochbehar Travels",
    )
    styles = document_styles("Booking", body_size=8.5)
    section = styles["section"]
    body = styles["body"]
    small = styles["small"]
    customer = getattr(booking, "customer", None)
    package = getattr(booking, "package", None)
    travel_dates = " - ".join(
        value for value in (
            _date(getattr(booking, "departure_date", None)),
            _date(getattr(booking, "return_date", None)),
        )
        if value
    )

    story = [
        brand_header("FINAL TOUR ITINERARY - CONFIRMED BOOKING", styles),
        Spacer(1, 4 * mm),
        Paragraph(escape(_text(getattr(package, "title", None) or booking.booking_type)), styles["title"]),
        _table(_voucher_label_rows([
            ("Booking reference", booking.booking_code),
            ("Prepared for", getattr(customer, "name", "") or _guest_name(booking)),
            ("Travel dates", travel_dates or "To be confirmed"),
            ("Itinerary days", f"{len(getattr(booking, 'trip_itinerary', []) or [])} planned day(s)"),
            ("Travellers", f"{_party_count(booking)} person(s)"),
            ("Booking status", _text(booking.status)),
        ], styles["label"], body), [42 * mm, 132 * mm]),
        section_header("TRAVELLERS", section),
    ]

    traveller_rows = [[
        Paragraph("Name", styles["table_header"]),
        Paragraph("Mobile", styles["table_header"]),
        Paragraph("Email", styles["table_header"]),
    ]]
    for traveller in booking.travellers:
        traveller_rows.append([
            _paragraph(traveller.full_name, small),
            _paragraph(traveller.mobile, small),
            _paragraph(traveller.email, small),
        ])
    if len(traveller_rows) == 1:
        traveller_rows.append([_paragraph("No traveller details supplied", small), "", ""])
    story.append(_table(traveller_rows, [62 * mm, 44 * mm, 62 * mm], repeat_rows=1))

    story.append(section_header("ITINERARY", section))
    itinerary_rows = [[
        Paragraph("Day", styles["table_header"]),
        Paragraph("Date", styles["table_header"]),
        Paragraph("Plan", styles["table_header"]),
        Paragraph("Overnight", styles["table_header"]),
    ]]
    for day in booking.trip_itinerary:
        itinerary_rows.append([
            _paragraph(day.day_number, small),
            _paragraph(_date(day.date), small),
            Paragraph(
                f"<b>{escape(_text(day.title))}</b><br/>{escape(_text(day.description)).replace(chr(10), '<br/>')}",
                small,
            ),
            _paragraph(day.overnight_location, small),
        ])
    if len(itinerary_rows) == 1:
        itinerary_rows.append([_paragraph("No itinerary supplied", small), "", "", ""])
    story.append(_table(itinerary_rows, [12 * mm, 28 * mm, 92 * mm, 42 * mm], repeat_rows=1))

    story.append(section_header("BOOKING COSTS", section))
    cost_rows = [[
        Paragraph("Particulars", styles["table_header"]),
        Paragraph("Quantity", styles["table_header"]),
        Paragraph("Unit price (INR)", styles["table_header"]),
        Paragraph("Total (INR)", styles["table_header"]),
    ]]
    for item in booking.trip_items:
        cost_rows.append([
            Paragraph(
                f"<b>{escape(_text(item.name))}</b><br/>{escape(_text(item.description))}",
                small,
            ),
            _paragraph(item.quantity, small),
            _paragraph(_money(item.unit_price), styles["right"]),
            _paragraph(_money(item.total_price), styles["right"]),
        ])
    cost_rows.extend([
        [_paragraph("Subtotal", styles["label"]), "", "", _paragraph(_money(booking.subtotal), styles["right"])],
        [_paragraph("Discount", styles["label"]), "", "", _paragraph(_money(booking.discount_amount), styles["right"])],
        [_paragraph("TOTAL", styles["label"]), "", "", _paragraph(_money(booking.total_amount), styles["amount"])],
    ])
    cost_table = _table(cost_rows, [82 * mm, 20 * mm, 34 * mm, 38 * mm], repeat_rows=1)
    cost_table.setStyle(TableStyle([
        ("BACKGROUND", (0, -1), (-1, -1), BRAND_PALE),
        ("LINEABOVE", (0, -3), (-1, -3), 0.8, BRAND_NAVY),
    ]))
    story.append(cost_table)
    for voucher_elements in (
        _hotel_voucher_elements(booking, section, body, small),
        _vehicle_voucher_elements(booking, section, body, small),
    ):
        if voucher_elements:
            story.extend([PageBreak(), *voucher_elements])
    document.build(story, onFirstPage=draw_page_footer, onLaterPages=draw_page_footer)
    return buffer.getvalue()


def build_booking_invoice_pdf(booking: Booking, payments: list[Any]) -> bytes:
    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=16 * mm,
        leftMargin=16 * mm,
        topMargin=12 * mm,
        bottomMargin=14 * mm,
        title=f"Invoice {booking.booking_code}",
        author="Coochbehar Travels",
    )
    _, title, section, body, small, right = _styles()
    customer = getattr(booking, "customer", None)
    package = getattr(booking, "package", None)
    total_amount = getattr(booking, "total_amount", Decimal("0"))
    paid_amount = getattr(booking, "paid_amount", Decimal("0"))
    due_amount = getattr(booking, "due_amount", None)
    if due_amount is None:
        due_amount = Decimal(str(total_amount or 0)) - Decimal(str(paid_amount or 0))

    story = [
        _voucher_header("BOOKING INVOICE", title, body),
        Spacer(1, 4 * mm),
        _table(
            _voucher_label_rows([
                ("Booking reference", booking.booking_code),
                ("Invoice date", _date(datetime.now().date())),
                ("Customer", getattr(customer, "name", "")),
                ("Email", getattr(customer, "email", "")),
                ("Mobile", getattr(customer, "mobile", "")),
                ("Package", getattr(package, "title", "") or _text(getattr(booking, "booking_type", ""))),
                ("Travel dates", " - ".join(
                    value for value in (
                        _date(getattr(booking, "departure_date", None)),
                        _date(getattr(booking, "return_date", None)),
                    )
                    if value
                )),
                ("Booking status", _text(getattr(booking, "status", ""))),
            ], small, body),
            [52 * mm, 122 * mm],
        ),
        section_header("CHARGES", section),
    ]

    cost_rows = [[
        _paragraph("Description", small),
        _paragraph("Qty", small),
        _paragraph("Unit price (INR)", small),
        _paragraph("Amount (INR)", small),
    ]]
    for item in getattr(booking, "trip_items", []) or []:
        description = _text(getattr(item, "name", "Booking item"))
        details = _text(getattr(item, "description", ""))
        if details:
            description = f"{description}\n{details}"
        cost_rows.append([
            _paragraph(description, small),
            _paragraph(getattr(item, "quantity", 1), right),
            _paragraph(_money(getattr(item, "unit_price", 0)), right),
            _paragraph(_money(getattr(item, "total_price", 0)), right),
        ])
    if len(cost_rows) == 1:
        cost_rows.append([
            _paragraph("Package charges", small),
            _paragraph(1, right),
            _paragraph(_money(getattr(booking, "subtotal", total_amount)), right),
            _paragraph(_money(getattr(booking, "subtotal", total_amount)), right),
        ])
    cost_rows.extend([
        [_paragraph("Subtotal", body), "", "", _paragraph(f"INR {_money(getattr(booking, 'subtotal', 0))}", right)],
        [_paragraph("Discount", body), "", "", _paragraph(f"- INR {_money(getattr(booking, 'discount_amount', 0))}", right)],
        [_paragraph("Total", body), "", "", _paragraph(f"INR {_money(total_amount)}", right)],
        [_paragraph("Paid", body), "", "", _paragraph(f"INR {_money(paid_amount)}", right)],
        [_paragraph("Balance due", body), "", "", _paragraph(f"INR {_money(due_amount)}", right)],
    ])
    story.append(_table(cost_rows, [78 * mm, 14 * mm, 40 * mm, 42 * mm], repeat_rows=1))

    story.append(section_header("PAYMENT HISTORY", section))
    payment_rows = [[
        _paragraph("Date", small),
        _paragraph("Amount (INR)", small),
        _paragraph("Method", small),
        _paragraph("Status", small),
        _paragraph("Transaction ID", small),
        _paragraph("Notes", small),
    ]]
    for payment in payments:
        payment_rows.append([
            _paragraph(_date(getattr(payment, "transaction_date", None)), small),
            _paragraph(_money(getattr(payment, "amount", 0)), right),
            _paragraph(_text(getattr(payment, "payment_method", "")) or "-", small),
            _paragraph(_text(getattr(payment, "status", "")) or "-", small),
            _paragraph(
                getattr(payment, "gateway_transaction_id", None)
                or getattr(payment, "reference", None)
                or "-",
                small,
            ),
            _paragraph(getattr(payment, "description", None) or "-", small),
        ])
    if len(payment_rows) == 1:
        payment_rows.append([_paragraph("No payments recorded", small), "", "", "", "", ""])
    story.append(_table(payment_rows, [27 * mm, 29 * mm, 25 * mm, 25 * mm, 35 * mm, 33 * mm], repeat_rows=1))

    document.build(story, onFirstPage=draw_page_footer, onLaterPages=draw_page_footer)
    return buffer.getvalue()


def build_booking_payment_receipt_pdf(booking: Booking, payment: Any) -> bytes:
    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=16 * mm,
        leftMargin=16 * mm,
        topMargin=12 * mm,
        bottomMargin=14 * mm,
        title=f"Payment Receipt {booking.booking_code}",
        author="Coochbehar Travels",
    )
    styles, _, section, body, small, _ = _styles()
    customer = getattr(booking, "customer", None)
    package = getattr(booking, "package", None)
    transaction_reference = (
        getattr(payment, "gateway_transaction_id", None)
        or getattr(payment, "reference", None)
        or getattr(payment, "transaction_code", None)
    )
    currency = _text(getattr(payment, "currency", None) or "INR")
    amount = _money(getattr(payment, "amount", 0))
    total_amount = _money(getattr(booking, "total_amount", 0))
    paid_amount = _money(getattr(booking, "paid_amount", 0))
    due_amount = _money(getattr(booking, "due_amount", 0))
    signature_table = full_width_table(
        [
            [
                _paragraph("GUEST SIGNATURE WITH DATE", small),
                _paragraph("RECEIVED BY / AUTHORISED SIGNATORY", small),
            ],
            ["____________________________", "____________________________"],
        ],
        [87 * mm, 87 * mm],
        width=A4_CONTENT_WIDTH,
        style=TableStyle([
            ("LINEABOVE", (0, 0), (-1, 0), 0.8, BRAND_ORANGE),
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 6),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]),
    )

    story = [
        brand_header("BOOKING PAYMENT RECEIPT", styles),
        Spacer(1, 4 * mm),
        Paragraph(
            "Acknowledgement of payment towards your travel booking.",
            body,
        ),
        _table(
            _voucher_label_rows([
                ("Receipt number", getattr(payment, "transaction_code", None) or getattr(payment, "id", "")),
                ("Receipt date", _date(datetime.now().date())),
                ("Booking reference", booking.booking_code),
                ("Received from", getattr(customer, "name", "") or _guest_name(booking)),
                ("Email", getattr(customer, "email", "")),
                ("Contact number", getattr(customer, "mobile", "") or _guest_contact(booking)),
                ("Package", getattr(package, "title", "") or _text(getattr(booking, "booking_type", ""))),
                ("Departure date", _date(getattr(booking, "departure_date", None))),
                ("No. of persons", f"{_party_count(booking)} PAX"),
            ], small, body),
            [52 * mm, 122 * mm],
        ),
        section_header("PAYMENT DETAILS", section),
        _table(
            _voucher_label_rows([
                ("Amount received (figures)", f"{currency} {amount}"),
                ("Amount received (words)", _amount_in_words(getattr(payment, "amount", None))),
                ("Payment date", _date(getattr(payment, "transaction_date", None))),
                ("Payment mode", _text(getattr(payment, "payment_method", ""))),
                ("Payment status", _text(getattr(payment, "status", ""))),
                ("Transaction / cheque number", transaction_reference),
                ("Notes", getattr(payment, "description", None)),
            ], small, body),
            [52 * mm, 122 * mm],
        ),
        Spacer(1, 4 * mm),
        section_header("BOOKING PAYMENT SUMMARY", section),
        _table(
            _voucher_label_rows([
                ("Total package amount", f"INR {total_amount}"),
                ("Total received to date", f"INR {paid_amount}"),
                ("Balance payable", f"INR {due_amount}"),
            ], small, body),
            [52 * mm, 122 * mm],
        ),
        Spacer(1, 4 * mm),
        Paragraph(
            "Thank you for choosing Coochbehar Travels. Please retain this receipt for your records.",
            small,
        ),
        Spacer(1, 10 * mm),
        signature_table,
    ]
    document.build(story, onFirstPage=draw_page_footer, onLaterPages=draw_page_footer)
    return buffer.getvalue()


async def generate_and_upload_booking_pdf(booking: Booking) -> dict[str, Any]:
    return await upload_content_to_cdn(
        content=build_booking_pdf(booking),
        filename=f"{booking.booking_code}.pdf",
        content_type="application/pdf",
        target_folder="temporary-uploads",
    )
