from datetime import datetime
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace

from pypdf import PdfReader

from app.schemas.quotation import QuotationResponse
from app.main import fastapi_app
from app.services.quotation_pdf_service import build_quotation_pdf


def test_quotation_response_schema_exposes_hotel_and_vehicle_details():
    assert "hotels" in QuotationResponse.model_fields
    assert "vehicles" in QuotationResponse.model_fields


def test_quotation_pdf_openapi_schema_documents_download_response():
    schema = fastapi_app.openapi()
    operation = schema["paths"]["/api/v1/admin/quotations/{quotation_id}/pdf"]["get"]
    pdf_response = operation["responses"]["200"]

    assert pdf_response["content"]["application/pdf"]["schema"] == {
        "type": "string",
        "format": "binary",
    }
    assert "Hotel and vehicle details are excluded from the PDF." in operation["description"]


def test_quotation_pdf_omits_hotel_and_vehicle_details_but_keeps_totals():
    quotation = SimpleNamespace(
        quotation_code="QT-PDF-001",
        tour_name="Sample Tour",
        travel_date=datetime(2026, 12, 1),
        return_date=datetime(2026, 12, 5),
        status="DRAFT",
        items=[
            SimpleNamespace(
                name="Hotel Room Package",
                description="Secret hotel details",
                quantity=1,
                unit_price=Decimal("100"),
                total_price=Decimal("100"),
                hotel=SimpleNamespace(
                    hotel_name="Hidden Hotel Name",
                    room_type="DELUXE",
                    check_in=datetime(2026, 12, 1),
                    check_out=datetime(2026, 12, 5),
                    room_count=1,
                    nights=4,
                ),
                vehicle=None,
            ),
            SimpleNamespace(
                name="Private Vehicle",
                description="Secret vehicle details",
                quantity=1,
                unit_price=Decimal("50"),
                total_price=Decimal("50"),
                hotel=None,
                vehicle=SimpleNamespace(
                    vehicle_name="Hidden Vehicle Name",
                    vehicle_type="SUV",
                    start_date=datetime(2026, 12, 1),
                    end_date=datetime(2026, 12, 5),
                    quantity=1,
                    rental_minutes=60,
                ),
            ),
            SimpleNamespace(
                name="Guide Service",
                description="Local guide",
                quantity=1,
                unit_price=Decimal("25"),
                total_price=Decimal("25"),
                hotel=None,
                vehicle=None,
            ),
        ],
        itinerary=[],
        subtotal=Decimal("175"),
        discount_amount=Decimal("0"),
        tax_amount=Decimal("0"),
        total_amount=Decimal("175"),
        customer=SimpleNamespace(name="Amit Guest"),
        inclusion=None,
        exclusion=None,
        important_notes=None,
        terms_and_conditions=None,
    )

    pdf = build_quotation_pdf(quotation)
    reader = PdfReader(BytesIO(pdf))
    text = "\n".join(page.extract_text() or "" for page in reader.pages)

    assert len(reader.pages[0].images) == 2
    assert "HOTEL ACCOMMODATION" not in text
    assert "TRANSPORTATION" not in text
    assert "Hidden Hotel Name" not in text
    assert "Hidden Vehicle Name" not in text
    assert "Hotel Room Package" not in text
    assert "Private Vehicle" not in text
    assert "Guide Service" in text
    assert "CUSTOMISED TOUR PROPOSAL" in text
    assert "DOMESTIC TOURS" in text
    assert "INTERNATIONAL TOURS" in text
    assert "CUSTOMISED TOURS" in text
    assert "99322 04885 / 77974 73127" in text
    assert "coochbehartravels2014@gmail.com" in text
    assert "info@gantabyaa.com" in text
    assert "Amit Guest" in text
    assert "INR 175.00" in text
