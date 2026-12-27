import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from io import BytesIO
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pypdf import PdfReader
from sqlalchemy import create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

compiles(JSONB, "sqlite")(lambda type_, compiler, **kw: "JSON")

from app.api.v1.admin.quotations import get_quotation, list_quotations
from app.api.v1.enduser.customer_tour import list_my_tours
from app.core.enums import (
    AccountRole,
    BookingSource,
    BookingStatus,
    EnquiryChannel,
    EnquiryStatus,
    EnquiryType,
    FinancialTransactionCategory,
    FinancialTransactionStatus,
    FinancialTransactionType,
    PaymentMethod,
    QuotationStatus,
    TourType,
)
from app.db.database import get_db
from app.main import fastapi_app as app
from app.models.base import Base
from app.models.account import Account
from app.models.booking import Booking
from app.models.destination import Destination
from app.models.enquiry import Enquiry
from app.models.financial_transaction import FinancialTransaction
from app.models.hotel import Hotel
from app.models.quotation import Quotation
from app.models.tour_package import TourPackage
from app.models.tour_variant import TourVariant
from app.schemas.booking import (
    BookingDetailResponse,
    BookingTravelerCreate,
    BookingTravelerUpdate,
    BookingTripItemResponse,
    OfflineBookingCreate,
)
from app.services.auth_service import AuthService
from app.services.booking_service import BookingService
from app.services.quotation_service import QuotationService
from app.utils.security import create_access_token

TEST_DATABASE_URL = "sqlite:///:memory:"
test_engine = create_engine(
    TEST_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)


def test_booking_detail_response_serializes_orm_travellers():
    booking_id = uuid.uuid4()
    traveler = SimpleNamespace(
        id=uuid.uuid4(),
        booking_id=booking_id,
        full_name="Alice Traveler",
        gender=None,
        date_of_birth=None,
        mobile=None,
        email=None,
        relationship_to_customer=None,
        is_primary=True,
    )
    booking = SimpleNamespace(
        id=booking_id,
        booking_code="BK-ORM-001",
        customer=None,
        enquiry=None,
        package=None,
        variant=None,
        departure=None,
        booking_type=TourType.DOMESTIC,
        source=BookingSource.WEBSITE,
        status=BookingStatus.TENTATIVE,
        total_amount=0,
        paid_amount=0,
        due_amount=0,
        travellers=[traveler],
        trip_items=[],
        trip_itinerary=[],
        status_history=[],
    )

    response = BookingDetailResponse.model_validate(booking)

    assert response.travellers[0].full_name == "Alice Traveler"
    assert response.travellers[0].booking_id == booking_id


def test_booking_trip_item_response_serializes_hotel_and_vehicle_as_arrays():
    timestamp = datetime.now(timezone.utc)
    trip_item_id = uuid.uuid4()
    booking_id = uuid.uuid4()
    hotel = SimpleNamespace(
        hotel_id=None,
        hotel_name="Sample hotel",
        check_in=timestamp,
        check_out=timestamp,
        nights=1,
        room_count=1,
        room_type=None,
        id=uuid.uuid4(),
        trip_item_id=trip_item_id,
        created_at=timestamp,
        updated_at=timestamp,
    )
    vehicle = SimpleNamespace(
        vehicle_id=None,
        vehicle_name="Sample vehicle",
        vehicle_type=None,
        start_date=timestamp,
        end_date=timestamp,
        rental_minutes=1,
        quantity=1,
        id=uuid.uuid4(),
        trip_item_id=trip_item_id,
        created_at=timestamp,
        updated_at=timestamp,
    )
    trip_item = SimpleNamespace(
        id=trip_item_id,
        booking_id=booking_id,
        item_type="other",
        name="Trip item",
        description=None,
        quantity=1,
        unit_price=0,
        total_price=0,
        hotel=hotel,
        vehicle=vehicle,
    )

    response = BookingTripItemResponse.model_validate(trip_item)

    assert len(response.hotel) == 1
    assert response.hotel[0].hotel_name == "Sample hotel"
    assert len(response.vehicle) == 1
    assert response.vehicle[0].vehicle_name == "Sample vehicle"


@pytest.fixture(scope="function", autouse=True)
def setup_database():
    Base.metadata.create_all(bind=test_engine)
    yield
    Base.metadata.drop_all(bind=test_engine)


@pytest.fixture
def db_session():
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client(db_session):
    def override_get_db():
        try:
            yield db_session
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def superadmin_user(db_session):
    user = Account(
        account_code="SA-001",
        name="Super Admin",
        email="superadmin@example.com",
        mobile="+919999999991",
        role=AccountRole.ADMIN,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


@pytest.fixture
def superadmin_auth_header(superadmin_user):
    token = create_access_token(
        subject=superadmin_user.id,
        role=superadmin_user.role.value,
        actor_type=superadmin_user.role.value,
        email=superadmin_user.email,
        mobile=superadmin_user.mobile,
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def test_customer(db_session):
    customer = Account(
        account_code="CUST-001",
        name="John Traveler",
        email="john@example.com",
        mobile="+919876543210",
        role=AccountRole.CUSTOMER,
        is_active=True,
    )
    db_session.add(customer)
    db_session.commit()
    db_session.refresh(customer)
    return customer


def test_offline_booking_service_accepts_actual_schema_contract(db_session, test_customer, superadmin_user):
    payload = OfflineBookingCreate(
        customer_id=test_customer.id,
        departure_date=date(2026, 10, 15),
        return_date=date(2026, 10, 20),
        adult_count=2,
        child_count=1,
        senior_count=0,
        total_selling_price=25000,
        advance_received=5000,
        payment_mode=PaymentMethod.CASH,
        source=BookingSource.OFFLINE,
        special_notes="Walk-in booking",
        travellers=[
            {
                "full_name": "Jane Traveler",
                "traveler_type": "ADULT",
                "gender": "FEMALE",
                "mobile": "+919876543210",
                "email": "jane@example.com",
                "is_primary": True,
            }
        ],
        items=[
            {
                "item_type": "other",
                "name": "Tour package",
                "quantity": 1,
                "unit_price": 25000,
                "total_price": 25000,
            }
        ],
    )

    booking = BookingService(db_session).create_offline_booking(payload, superadmin_user)

    assert booking.customer_id == test_customer.id
    assert booking.total_amount == 25000
    assert booking.paid_amount == 5000
    assert booking.due_amount == 20000
    assert booking.notes == "Walk-in booking"
    assert booking.source == BookingSource.OFFLINE
    assert booking.travellers[0].full_name == "Jane Traveler"


def test_booking_primary_traveller_matches_customer_mobile_then_email(
    db_session,
    test_customer,
    superadmin_user,
):
    payload = OfflineBookingCreate(
        customer_id=test_customer.id,
        total_selling_price=1000,
        travellers=[
            {
                "full_name": "Email Match",
                "mobile": "+10000000001",
                "email": test_customer.email,
                "is_primary": True,
            },
            {
                "full_name": "Mobile Match",
                "mobile": test_customer.mobile,
                "email": "not-the-customer@example.com",
                "is_primary": True,
            },
            {
                "full_name": "Unmatched Traveller",
                "mobile": "+10000000003",
                "email": "other@example.com",
                "is_primary": True,
            },
        ],
    )

    service = BookingService(db_session)
    booking = service.create_offline_booking(payload, superadmin_user)
    assert {
        traveller.full_name
        for traveller in booking.travellers
        if traveller.is_primary
    } == {"Mobile Match"}

    mobile_match = next(
        traveller
        for traveller in booking.travellers
        if traveller.full_name == "Mobile Match"
    )
    service.update_traveller(
        booking.id,
        mobile_match.id,
        BookingTravelerUpdate(mobile="+10000000002"),
    )
    db_session.expire_all()
    updated_booking = service.get_booking(booking.id)
    assert {
        traveller.full_name
        for traveller in updated_booking.travellers
        if traveller.is_primary
    } == {"Email Match"}

    email_match = next(
        traveller
        for traveller in updated_booking.travellers
        if traveller.full_name == "Email Match"
    )
    service.update_traveller(
        booking.id,
        email_match.id,
        BookingTravelerUpdate(is_primary=False),
    )
    service.add_traveller(
        booking.id,
        BookingTravelerCreate(
            full_name="Forged Primary",
            mobile="+10000000004",
            email="forged@example.com",
            is_primary=True,
        ),
        customer_id=test_customer.id,
    )
    db_session.expire_all()
    final_booking = service.get_booking(booking.id)
    assert {
        traveller.full_name
        for traveller in final_booking.travellers
        if traveller.is_primary
    } == {"Email Match"}


def test_duplicate_travellers_cannot_be_saved_in_one_booking(
    db_session,
    test_customer,
    superadmin_user,
):
    duplicate_payload = OfflineBookingCreate(
        customer_id=test_customer.id,
        total_selling_price=1000,
        travellers=[
            {
                "full_name": "Alex Traveler",
                "mobile": "+10000000011",
                "email": "alex-one@example.com",
            },
            {
                "full_name": " alex  traveler ",
                "mobile": "+10000000011",
                "email": "alex-two@example.com",
            },
        ],
    )
    service = BookingService(db_session)
    with pytest.raises(HTTPException) as create_error:
        service.create_offline_booking(duplicate_payload, superadmin_user)
    assert create_error.value.status_code == 409

    valid_payload = OfflineBookingCreate(
        customer_id=test_customer.id,
        total_selling_price=1000,
        travellers=[
            {
                "full_name": "Alex Traveler",
                "mobile": "+10000000011",
                "email": "family@example.com",
            },
            {
                "full_name": "Jamie Traveler",
                "mobile": "+10000000012",
                "email": "family@example.com",
            },
        ],
    )
    booking = service.create_offline_booking(valid_payload, superadmin_user)
    second_traveller = next(
        traveller
        for traveller in booking.travellers
        if traveller.full_name == "Jamie Traveler"
    )

    with pytest.raises(HTTPException) as add_error:
        service.add_traveller(
            booking.id,
            BookingTravelerCreate(
                full_name="Alex Traveler",
                mobile="+10000000013",
                email="family@example.com",
            ),
        )
    assert add_error.value.status_code == 409

    with pytest.raises(HTTPException) as update_error:
        service.update_traveller(
            booking.id,
            second_traveller.id,
            BookingTravelerUpdate(full_name="Alex Traveler"),
        )
    assert update_error.value.status_code == 409


def test_customer_tours_uses_booking_itinerary_dates(db_session, test_customer, superadmin_user):
    payload = OfflineBookingCreate(
        customer_id=test_customer.id,
        departure_date=date(2026, 10, 15),
        return_date=date(2026, 10, 20),
        adult_count=2,
        child_count=0,
        senior_count=0,
        total_selling_price=25000,
        advance_received=0,
        payment_mode=PaymentMethod.CASH,
        source=BookingSource.OFFLINE,
        travellers=[{"full_name": "Tour Guest", "is_primary": True}],
    )
    booking = BookingService(db_session).create_offline_booking(payload, superadmin_user)

    assert booking.departure_date == date(2026, 10, 15)
    assert booking.return_date == date(2026, 10, 20)

    response = list_my_tours(
        page=1,
        page_size=20,
        month=10,
        year=2026,
        status=None,
        current_customer=test_customer,
        db=db_session,
    )

    assert len(response.data) == 1
    assert response.data[0].departure_date == date(2026, 10, 15)
    assert response.data[0].return_date == date(2026, 10, 20)
    assert response.data[0].destination_id is None
    assert response.pagination.total_items == 1
    assert response.pagination.current_page == 1


@pytest.mark.parametrize("operation", ["add", "update", "delete"])
def test_customer_cannot_manage_travellers_on_another_booking(operation):
    service = BookingService.__new__(BookingService)
    service.get_booking = lambda booking_id: SimpleNamespace(customer_id=uuid.uuid4())
    booking_id = uuid.uuid4()
    traveller_id = uuid.uuid4()
    customer_id = uuid.uuid4()

    with pytest.raises(HTTPException) as exc_info:
        if operation == "add":
            service.add_traveller(
                booking_id,
                BookingTravelerCreate(full_name="Guest"),
                customer_id=customer_id,
            )
        elif operation == "update":
            service.update_traveller(
                booking_id,
                traveller_id,
                BookingTravelerUpdate(full_name="Guest"),
                customer_id=customer_id,
            )
        else:
            service.delete_traveller(
                booking_id,
                traveller_id,
                customer_id=customer_id,
            )

    assert exc_info.value.status_code == 404


def test_offline_booking_resolves_destination_and_dates_from_payload_or_references(
    db_session,
    test_customer,
    superadmin_user,
):
    package_destination = Destination(name="Package destination", slug="package-destination")
    enquiry_destination = Destination(name="Enquiry destination", slug="enquiry-destination")
    db_session.add_all([package_destination, enquiry_destination])
    db_session.flush()

    package = TourPackage(
        tour_code="PKG-BOOKING1",
        slug="booking-fallback-package",
        title="Fallback package",
        destination_id=package_destination.id,
    )
    enquiry = Enquiry(
        enquiry_code="ENQ-BOOKING1",
        customer_id=test_customer.id,
        enquiry_type=EnquiryType.FIXED_TOUR,
        channel=EnquiryChannel.WEBSITE,
        destination_id=enquiry_destination.id,
        travel_date=date(2026, 11, 1),
        travel_duration_day=4,
    )
    db_session.add_all([package, enquiry])
    db_session.flush()

    explicit_payload = OfflineBookingCreate(
        customer_id=test_customer.id,
        enquiry_id=enquiry.id,
        package_id=package.id,
        destination_id=enquiry_destination.id,
        departure_date=date(2026, 12, 10),
        return_date=date(2026, 12, 14),
        total_selling_price=1000,
        travellers=[],
    )
    explicit_booking = BookingService(db_session).create_offline_booking(
        explicit_payload,
        superadmin_user,
    )

    assert explicit_booking.destination_id == enquiry_destination.id
    assert explicit_booking.departure_date == date(2026, 12, 10)
    assert explicit_booking.return_date == date(2026, 12, 14)

    fallback_payload = OfflineBookingCreate(
        customer_id=test_customer.id,
        enquiry_id=enquiry.id,
        package_id=package.id,
        total_selling_price=1000,
        travellers=[],
    )
    fallback_booking = BookingService(db_session).create_offline_booking(
        fallback_payload,
        superadmin_user,
    )

    assert fallback_booking.destination_id == package_destination.id
    assert fallback_booking.departure_date == date(2026, 11, 1)
    assert fallback_booking.return_date == date(2026, 11, 4)

    enquiry_only_payload = OfflineBookingCreate(
        customer_id=test_customer.id,
        enquiry_id=enquiry.id,
        total_selling_price=1000,
        travellers=[],
    )
    enquiry_only_booking = BookingService(db_session).create_offline_booking(
        enquiry_only_payload,
        superadmin_user,
    )

    assert enquiry_only_booking.destination_id == enquiry_destination.id
    assert enquiry_only_booking.departure_date == date(2026, 11, 1)
    assert enquiry_only_booking.return_date == date(2026, 11, 4)


def test_admin_create_booking_returns_payload_dates(client, superadmin_auth_header, test_customer, db_session):
    destination = Destination(name="Booking API destination", slug="booking-api-destination")
    db_session.add(destination)
    db_session.flush()

    response = client.post(
        "/api/v1/admin/bookings",
        headers=superadmin_auth_header,
        json={
            "customer_id": str(test_customer.id),
            "destination_id": str(destination.id),
            "departure_date": "2026-10-15",
            "return_date": "2026-10-20",
            "adult_count": 2,
            "child_count": 0,
            "senior_count": 0,
            "total_selling_price": 25000,
            "advance_received": 0,
            "payment_mode": "CASH",
            "source": "OFFLINE",
            "travellers": [{"full_name": "Tour Guest", "is_primary": True}],
        },
    )

    assert response.status_code == 201, response.text
    booking_data = response.json()["data"]
    assert booking_data["destination_id"] == str(destination.id)
    assert booking_data["customer"]["name"] == test_customer.name
    assert booking_data["customer"]["mobile"] == test_customer.mobile
    assert "customer_name" not in booking_data
    assert "customer_mobile" not in booking_data
    assert booking_data["departure_date"] == "2026-10-15"
    assert booking_data["return_date"] == "2026-10-20"
    itinerary_dates = [day["date"][:10] for day in booking_data["itinerary"]]
    assert "2026-10-15" in itinerary_dates
    assert "2026-10-20" in itinerary_dates

    list_response = client.get("/api/v1/admin/bookings", headers=superadmin_auth_header)
    assert list_response.status_code == 200, list_response.text
    list_payload = list_response.json()
    assert list_payload["success"] is True
    assert list_payload["message"] == "Items fetched successfully"
    listed_booking = list_payload["data"][0]
    assert set(listed_booking) == {
        "id", "booking_code", "customer", "enquiry_id", "destination_id",
        "destination_name", "package", "variant", "departure_id",
        "departure_date", "return_date", "booking_type", "source", "status",
        "total_amount", "paid_amount", "due_amount",
    }

    day_response = client.get(
        "/api/v1/admin/bookings/day/2026-10-15",
        headers=superadmin_auth_header,
    )
    assert day_response.status_code == 200, day_response.text
    day_payload = day_response.json()
    assert len(day_payload["data"]) == 1
    day_booking = day_payload["data"][0]
    assert day_booking["enquiry"] is None
    assert "enquiry_id" not in day_booking

    detail_response = client.get(
        f"/api/v1/admin/bookings/{booking_data['id']}",
        headers=superadmin_auth_header,
    )
    assert detail_response.status_code == 200, detail_response.text
    detail_booking = detail_response.json()["data"]
    assert detail_booking["enquiry_id"] is None
    assert "enquiry" not in detail_booking


def test_admin_send_booking_pdf_success_and_latency(client, superadmin_auth_header, test_customer, db_session, monkeypatch):
    destination = Destination(name="Send booking destination", slug="send-booking-destination")
    db_session.add(destination)
    db_session.flush()

    create_response = client.post(
        "/api/v1/admin/bookings",
        headers=superadmin_auth_header,
        json={
            "customer_id": str(test_customer.id),
            "destination_id": str(destination.id),
            "departure_date": "2026-10-15",
            "return_date": "2026-10-20",
            "adult_count": 1,
            "child_count": 0,
            "senior_count": 0,
            "total_selling_price": 15000,
            "advance_received": 0,
            "payment_mode": "CASH",
            "source": "OFFLINE",
            "travellers": [{"full_name": "Send PDF Guest", "is_primary": True}],
        },
    )
    assert create_response.status_code == 201, create_response.text
    booking_id = create_response.json()["data"]["id"]

    captured = {}

    def fake_send_email(self, to_email, subject, body, attachments=None, html_body=None):
        captured["to_email"] = to_email
        captured["subject"] = subject
        captured["attachments"] = attachments
        return {"accepted": True, "refused_recipients": {}}

    monkeypatch.setattr("app.email.service.EmailService.send_email", fake_send_email)
    monkeypatch.setattr("app.services.booking_service.build_booking_pdf", lambda booking: b"%PDF-1.4 test")

    started = perf_counter()
    response = client.post(
        f"/api/v1/admin/bookings/{booking_id}/send",
        headers=superadmin_auth_header,
        json={"recipient_email": "customer@example.com"},
    )
    elapsed = perf_counter() - started

    assert response.status_code == 200, response.text
    assert response.json()["message"] == "Booking PDF sent successfully"
    assert captured["to_email"] == "customer@example.com"
    assert captured["attachments"][0][2] == "application/pdf"
    assert elapsed < 2.0


def test_booking_can_be_created_without_hotel_or_vehicle_details_then_filled_later(
    client,
    superadmin_auth_header,
    test_customer,
):
    create_response = client.post(
        "/api/v1/admin/bookings",
        headers=superadmin_auth_header,
        json={
            "customer_id": str(test_customer.id),
            "total_selling_price": 25000,
            "items": [
                {
                    "item_type": "hotel",
                    "name": "Accommodation",
                    "unit_price": 10000,
                    "total_price": 10000,
                },
                {
                    "item_type": "transport",
                    "name": "Ground transport",
                    "unit_price": 5000,
                    "total_price": 5000,
                },
            ],
        },
    )

    assert create_response.status_code == 201, create_response.text
    booking = create_response.json()["data"]
    hotel_item, vehicle_item = booking["items"]
    assert hotel_item["hotel"] == []
    assert vehicle_item["vehicle"] == []

    hotel_response = client.put(
        f"/api/v1/admin/bookings/{booking['id']}/trip-items/{hotel_item['id']}/hotel",
        headers=superadmin_auth_header,
        json={
            "hotel_name": "Hotel Jagdamba",
            "check_in": "2026-12-01T00:00:00Z",
            "check_out": "2026-12-03T00:00:00Z",
            "nights": 2,
            "room_type": "DOUBLE",
            "place": "Katra",
            "address": "Railway Road",
        },
    )
    vehicle_response = client.put(
        f"/api/v1/admin/bookings/{booking['id']}/trip-items/{vehicle_item['id']}/vehicle",
        headers=superadmin_auth_header,
        json={
            "vehicle_name": "Innova",
            "vehicle_type": "Tempo",
            "start_date": "2026-12-01T00:00:00Z",
            "end_date": "2026-12-03T00:00:00Z",
            "rental_minutes": 60,
            "pickup_location": "Katra Railway Station",
            "registration_number": "WB01A1234",
        },
    )

    assert hotel_response.status_code == 200, hotel_response.text
    assert vehicle_response.status_code == 200, vehicle_response.text
    assert hotel_response.json()["data"]["hotel_name"] == "Hotel Jagdamba"
    assert vehicle_response.json()["data"]["vehicle_name"] == "Innova"

    voucher = client.get(
        f"/api/v1/admin/bookings/{booking['id']}/vouchers/hotel.pdf",
        headers=superadmin_auth_header,
    )
    assert voucher.status_code == 200, voucher.text
    assert voucher.headers["content-type"] == "application/pdf"

    vehicle_voucher = client.get(
        f"/api/v1/admin/bookings/{booking['id']}/vouchers/vehicle.pdf",
        headers=superadmin_auth_header,
    )
    assert vehicle_voucher.status_code == 200, vehicle_voucher.text
    assert vehicle_voucher.headers["content-type"] == "application/pdf"


def test_booking_hotel_and_vehicle_put_routes_create_first_trip_items(
    client,
    superadmin_auth_header,
    test_customer,
):
    create_response = client.post(
        "/api/v1/admin/bookings",
        headers=superadmin_auth_header,
        json={"customer_id": str(test_customer.id), "total_selling_price": 25000},
    )
    assert create_response.status_code == 201, create_response.text
    booking_id = create_response.json()["data"]["id"]
    assert create_response.json()["data"]["items"] == []

    hotel_response = client.put(
        f"/api/v1/admin/bookings/{booking_id}/trip-items/new/hotel",
        headers=superadmin_auth_header,
        json={
            "hotel_name": "Hotel Jagdamba",
            "check_in": "2026-12-01T00:00:00Z",
            "check_out": "2026-12-03T00:00:00Z",
            "nights": 2,
            "room_count": 1,
        },
    )
    vehicle_response = client.put(
        f"/api/v1/admin/bookings/{booking_id}/trip-items/new/vehicle",
        headers=superadmin_auth_header,
        json={
            "vehicle_name": "Innova",
            "start_date": "2026-12-01T00:00:00Z",
            "end_date": "2026-12-03T00:00:00Z",
            "rental_minutes": 60,
            "quantity": 1,
        },
    )

    assert hotel_response.status_code == 200, hotel_response.text
    assert vehicle_response.status_code == 200, vehicle_response.text
    assert hotel_response.json()["data"]["hotel_name"] == "Hotel Jagdamba"
    assert vehicle_response.json()["data"]["vehicle_name"] == "Innova"

    detail_response = client.get(
        f"/api/v1/admin/bookings/{booking_id}",
        headers=superadmin_auth_header,
    )
    assert detail_response.status_code == 200, detail_response.text
    items = detail_response.json()["data"]["items"]
    assert [item["item_type"] for item in items] == ["hotel", "transport"]
    assert items[0]["hotel"][0]["hotel_name"] == "Hotel Jagdamba"
    assert items[1]["vehicle"][0]["vehicle_name"] == "Innova"


def test_offline_booking_service_uses_package_id_schema_contract(db_session, test_customer, superadmin_user):
    package_id = uuid.uuid4()
    payload = OfflineBookingCreate(
        customer_id=test_customer.id,
        package_id=package_id,
        departure_date=date(2026, 10, 15),
        total_selling_price=25000,
        advance_received=5000,
        payment_mode=PaymentMethod.CASH,
        source=BookingSource.OFFLINE,
        travellers=[
            {
                "full_name": "Tour Guest",
                "mobile": "+919876543211",
                "email": "guest@example.com",
                "is_primary": True,
            }
        ],
    )

    booking = BookingService(db_session).create_offline_booking(payload, superadmin_user)

    assert booking.package_id == package_id


def test_offline_booking_service_uses_tour_offer_id_schema_contract(db_session, test_customer, superadmin_user):
    offer_id = uuid.uuid4()
    payload = OfflineBookingCreate(
        customer_id=test_customer.id,
        tour_offer_id=offer_id,
        departure_date=date(2026, 10, 15),
        total_selling_price=25000,
        advance_received=5000,
        payment_mode=PaymentMethod.CASH,
        source=BookingSource.OFFLINE,
        travellers=[
            {
                "full_name": "Offer Traveler",
                "mobile": "+919876543212",
                "email": "offer@example.com",
                "is_primary": True,
            }
        ],
    )

    booking = BookingService(db_session).create_offline_booking(payload, superadmin_user)

    assert booking.offer_id == offer_id


def test_destination_crud(client, superadmin_auth_header, db_session):
    # Create destination
    resp = client.post(
        "/api/v1/admin/destinations/",
        headers=superadmin_auth_header,
        json={
            "name": "Darjeeling Hills",
            "slug": "darjeeling-hills",
            "state": "West Bengal",
            "country": "India",
            "description": "Queen of the hills",
            "is_active": True,
        },
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["success"] is True
    assert resp.json()["message"] == "Destination created successfully"
    assert "data" not in resp.json()

    # Find the created destination id from list/search response.
    list_resp = client.get(
        "/api/v1/admin/destinations/",
        headers=superadmin_auth_header,
        params={"search": "darjeeling-hills"},
    )
    assert list_resp.status_code == 200
    items = list_resp.json()["data"]
    assert len(items) >= 1
    destination_item = next(item for item in items if item["slug"] == "darjeeling-hills")
    dest_id = destination_item["id"]
    assert destination_item["tour_package_count"] == 0
    assert destination_item["hotel_count"] == 0

    # Public list
    pub_resp = client.get("/api/v1/public/destinations/")
    assert pub_resp.status_code == 200
    assert any(d["slug"] == "darjeeling-hills" for d in pub_resp.json()["data"])

    # Update destination
    up_resp = client.patch(
        f"/api/v1/admin/destinations/{dest_id}",
        headers=superadmin_auth_header,
        json={"name": "Darjeeling & Kalimpong"},
    )
    assert up_resp.status_code == 200
    assert up_resp.json()["success"] is True
    assert up_resp.json()["message"] == "Destination updated successfully"
    assert "data" not in up_resp.json()

    destination = db_session.get(Destination, uuid.UUID(dest_id))
    destination.is_active = False
    db_session.commit()

    reactivate_resp = client.patch(
        f"/api/v1/admin/destinations/{dest_id}",
        headers=superadmin_auth_header,
        json={"is_active": True},
    )
    assert reactivate_resp.status_code == 200, reactivate_resp.text
    assert destination.is_active is True

    package = TourPackage(
        tour_code="DEST-001",
        slug="destination-linked-tour",
        title="Destination Linked Tour",
        destination_id=uuid.UUID(dest_id),
    )
    db_session.add(package)
    db_session.commit()

    blocked_del_resp = client.delete(
        f"/api/v1/admin/destinations/{dest_id}",
        headers=superadmin_auth_header,
    )
    assert blocked_del_resp.status_code == 409
    assert "used by tour packages" in blocked_del_resp.json()["message"]

    package_count_response = client.get(
        "/api/v1/admin/destinations/",
        headers=superadmin_auth_header,
        params={"search": "darjeeling-hills"},
    )
    package_counts = package_count_response.json()["data"][0]
    assert package_counts["tour_package_count"] == 1
    assert package_counts["hotel_count"] == 0

    package.destination_id = None
    db_session.commit()

    hotel = Hotel(
        name="Linked Hotel",
        destination_id=uuid.UUID(dest_id),
    )
    db_session.add(hotel)
    db_session.commit()

    blocked_hotel_del_resp = client.delete(
        f"/api/v1/admin/destinations/{dest_id}",
        headers=superadmin_auth_header,
    )
    assert blocked_hotel_del_resp.status_code == 409
    assert "used by hotels" in blocked_hotel_del_resp.json()["message"]

    package.destination_id = uuid.UUID(dest_id)
    db_session.commit()

    target_destination = Destination(
        name="Transfer Target",
        slug="transfer-target",
        country="India",
    )
    db_session.add(target_destination)
    db_session.commit()

    transfer_resp = client.post(
        "/api/v1/admin/destinations/bulk-transfer",
        headers=superadmin_auth_header,
        json={
            "source_destination_id": dest_id,
            "target_destination_id": str(target_destination.id),
        },
    )
    assert transfer_resp.status_code == 200, transfer_resp.text
    assert transfer_resp.json()["data"]["tour_packages_transferred"] == 1
    assert transfer_resp.json()["data"]["hotels_transferred"] == 1

    transferred_destination_list = client.get(
        "/api/v1/admin/destinations/",
        headers=superadmin_auth_header,
        params={"search": "transfer-target"},
    )
    transferred_counts = transferred_destination_list.json()["data"][0]
    assert transferred_counts["tour_package_count"] == 1
    assert transferred_counts["hotel_count"] == 1

    # Soft delete
    del_resp = client.delete(f"/api/v1/admin/destinations/{dest_id}", headers=superadmin_auth_header)
    assert del_resp.status_code == 200
    assert del_resp.json()["success"] is True
    assert del_resp.json()["message"] == "Destination deleted successfully"


def test_vendor_and_expenses(client, superadmin_auth_header):
    # Create Vendor
    v_resp = client.post(
        "/api/v1/admin/vendors/",
        headers=superadmin_auth_header,
        json={
            "type": "HOTEL",
            "name": "Himalayan Retreat Hotel",
            "contact": "+919800011223",
            "email": "sharma@retreat.com",
            "address": "Darjeeling",
        },
    )
    assert v_resp.status_code == 201, v_resp.text
    vendor_id = v_resp.json()["data"]["id"]

    # List vendors
    v_list = client.get("/api/v1/admin/vendors/", headers=superadmin_auth_header)
    assert v_list.status_code == 200
    assert len(v_list.json()["data"]) >= 1

    # Create Expense
    exp_resp = client.post(
        "/api/v1/admin/expenses/",
        headers=superadmin_auth_header,
        json={
            "expense_category": "OFFICE_RENT",
            "amount": 25000.0,
            "payment_method": "NET_BANKING",
            "description": "Monthly Office Rent",
        },
    )
    assert exp_resp.status_code == 201, exp_resp.text
    assert float(exp_resp.json()["data"]["amount"]) == 25000.0

    # List Expenses
    exp_list = client.get("/api/v1/admin/expenses/", headers=superadmin_auth_header)
    assert exp_list.status_code == 200
    assert len(exp_list.json()["data"]) >= 1


def test_admin_quotation_list_response_contract():
    with patch("app.api.v1.admin.quotations.QuotationService") as mock_service:
        item = MagicMock()
        item.id = uuid.uuid4()
        item.quotation_code = "QT-1001-V1"
        item.tour_name = "Bengal Heritage Tour"
        item.travel_date = datetime(2026, 9, 25, 9, 2, 39, 625000, tzinfo=timezone.utc)
        item.return_date = datetime(2026, 9, 30, 9, 2, 39, 625000, tzinfo=timezone.utc)
        item.total_amount = 1250.00
        item.valid_until = datetime(2026, 9, 27, 9, 2, 39, 625000, tzinfo=timezone.utc)
        item.version = 1
        item.status = "DRAFT"

        mock_service.return_value.list_all_quotations.return_value = {
            "items": [item],
            "page": 1,
            "page_size": 20,
            "total_items": 1,
            "total_pages": 1,
        }

        response = list_quotations(
            page=1,
            page_size=20,
            status_filter=None,
            search=None,
            db=MagicMock(),
            current_user=MagicMock(),
        )

        assert response.success is True
        assert response.message == "Items fetched successfully"
        assert response.pagination.current_page == 1
        assert response.pagination.page_size == 20
        assert response.pagination.total_items == 1
        assert response.pagination.total_pages == 1
        assert response.data[0].model_dump().keys() == {
            "tour_name",
            "travel_date",
            "return_date",
            "total_amount",
            "valid_until",
            "id",
            "quotation_code",
            "version",
            "status",
        }


def test_admin_quotation_detail_response_contract():
    item = SimpleNamespace()
    item.id = uuid.uuid4()
    item.quotation_code = "QT-1001-V1"
    item.customer_id = uuid.uuid4()
    item.enquiry_id = uuid.uuid4()
    item.package_id = uuid.uuid4()
    item.variant_id = uuid.uuid4()
    item.destination_id = uuid.uuid4()
    item.created_by_account_id = uuid.uuid4()
    item.tour_name = "Andaman Escape"
    item.travel_date = datetime(2026, 9, 25, 9, 34, 51, 979000, tzinfo=timezone.utc)
    item.return_date = datetime(2026, 9, 30, 9, 34, 51, 979000, tzinfo=timezone.utc)
    item.subtotal = 1000.00
    item.discount_amount = 50.00
    item.tax_amount = 75.00
    item.total_amount = 1025.00
    item.valid_until = datetime(2026, 9, 27, 9, 34, 51, 979000, tzinfo=timezone.utc)
    item.terms_and_conditions = "Terms"
    item.important_notes = "Notes"
    item.inclusion = "Inclusion"
    item.exclusion = "Exclusion"
    item.version = 1
    item.status = "DRAFT"
    item.created_by = SimpleNamespace(
        id=item.created_by_account_id,
        name="Support Admin",
        email="support@example.com",
        profile_pic="https://img.example.com/admin.png",
    )
    item.customer = SimpleNamespace(
        id=item.customer_id,
        name="Alice Customer",
        mobile="9876543210",
        email="alice@example.com",
        profile_pic="https://img.example.com/customer.png",
    )
    item.package = SimpleNamespace(
        id=item.package_id,
        title="Beach Delight",
        description="Enjoy the coast",
    )
    item.variant = SimpleNamespace(
        id=item.variant_id,
        name="Classic Summer",
        season_name="Summer",
        banner={"image": "https://img.example.com/banner.jpg", "video": "https://video.example.com/banner.mp4"},
    )
    item.destination = SimpleNamespace(id=item.destination_id, name="Andaman")
    item.created_at = datetime(2026, 9, 25, 9, 34, 51, 979000, tzinfo=timezone.utc)
    item.updated_at = datetime(2026, 9, 25, 9, 34, 51, 979000, tzinfo=timezone.utc)
    item.sent_at = None
    item.accepted_at = None
    item.rejected_at = None
    item.rejected_reason = None
    now = datetime(2026, 9, 25, 9, 34, 51, 979000, tzinfo=timezone.utc)
    item.items = [
        SimpleNamespace(
            id=uuid.uuid4(),
            quotation_id=item.id,
            item_type="hotel",
            name="Hotel Room",
            description="Hotel description",
            quantity=1,
            unit_price=100,
            total_price=100,
            created_at=now,
            updated_at=now,
            hotel=SimpleNamespace(
                id=uuid.uuid4(),
                trip_item_id=uuid.uuid4(),
                hotel_name="Hotel Jagdamba",
                check_in=now,
                check_out=now,
                nights=2,
                place="Katra",
                address="Railway Road",
                contact_person="Front Desk",
                contact_number="9876543210",
                paid_by_traveller=False,
                created_at=now,
                updated_at=now,
            ),
            vehicle=None,
        ),
        SimpleNamespace(
            id=uuid.uuid4(),
            quotation_id=item.id,
            item_type="transport",
            name="Private Vehicle",
            description="Vehicle description",
            quantity=1,
            unit_price=50,
            total_price=50,
            created_at=now,
            updated_at=now,
            hotel=None,
            vehicle=SimpleNamespace(
                id=uuid.uuid4(),
                trip_item_id=uuid.uuid4(),
                vehicle_name="Innova",
                start_date=now,
                end_date=now,
                rental_minutes=60,
                pickup_location="Station",
                drop_location="Hotel",
                owner_name="Vehicle Owner",
                driver_name="Driver",
                registration_number="WB01A1234",
                paid_by_traveller=True,
                created_at=now,
                updated_at=now,
            ),
        ),
        SimpleNamespace(
            id=uuid.uuid4(),
            quotation_id=item.id,
            item_type="guide",
            name="Local Guide",
            description="Guide service",
            quantity=1,
            unit_price=25,
            total_price=25,
            created_at=now,
            updated_at=now,
            hotel=None,
            vehicle=None,
        ),
    ]
    item.hotels = []
    item.vehicles = []
    item.itinerary = []

    with patch("app.api.v1.admin.quotations.QuotationService") as mock_service:
        mock_service.return_value.get_quotation.return_value = item

        response = get_quotation(
            quotation_id=item.id,
            db=MagicMock(),
            current_user=MagicMock(),
        )

        assert response.success is True
        assert response.data.customer.name == "Alice Customer"
        assert response.data.package.name == "Beach Delight"
        assert response.data.variant.name == "Classic Summer"
        assert response.data.destination.name == "Andaman"
        assert response.data.created_by.name == "Support Admin"
        assert response.data.quotation_code == "QT-1001-V1"
        assert response.data.status == "DRAFT"
        response_data = response.data.model_dump()
        assert response_data["hotels"][0]["hotel_name"] == "Hotel Jagdamba"
        assert response_data["hotels"][0]["paid_by_traveller"] is False
        assert response_data["vehicles"][0]["vehicle_name"] == "Innova"
        assert response_data["vehicles"][0]["paid_by_traveller"] is True
        assert [entry.name for entry in response.data.items] == ["Local Guide"]


def test_quotation_without_hotel_or_vehicle_is_visible_to_enduser(
    client,
    superadmin_auth_header,
    test_customer,
    db_session,
):
    enquiry = Enquiry(
        enquiry_code="ENQ-QUOT-DRAFT-001",
        customer_id=test_customer.id,
        enquiry_type=EnquiryType.FIXED_TOUR,
        channel=EnquiryChannel.WHATSAPP,
        status=EnquiryStatus.NEW,
        enquirer_name="John Traveler",
        enquirer_phone="+919876543210",
        enquirer_email="john@example.com",
    )
    db_session.add(enquiry)
    db_session.commit()
    db_session.refresh(enquiry)

    response = client.post(
        "/api/v1/admin/quotations/",
        headers=superadmin_auth_header,
        json={"enquiry_id": str(enquiry.id)},
    )

    assert response.status_code == 201, response.text
    data = response.json()["data"]
    assert data["status"] == QuotationStatus.DRAFT.value
    assert data["hotels"] == []
    assert data["vehicles"] == []

    status_response = client.patch(
        f"/api/v1/admin/quotations/{data['id']}/status",
        headers=superadmin_auth_header,
        json={"status": QuotationStatus.SENT.value},
    )
    assert status_response.status_code == 200, status_response.text

    customer_token = create_access_token(
        subject=test_customer.id,
        role=AccountRole.CUSTOMER.value,
    )
    quotation_code = data["quotation_code"]
    detail_response = client.get(
        f"/api/v1/quotations/{quotation_code}",
        headers={"Authorization": f"Bearer {customer_token}"},
    )
    assert detail_response.status_code == 200, detail_response.text
    detail_data = detail_response.json()["data"]
    assert detail_data["quotation_code"] == quotation_code
    assert "id" not in detail_data

    enduser_response = client.get(
        f"/api/v1/quotations/enquiry/{enquiry.enquiry_code}",
        headers={"Authorization": f"Bearer {customer_token}"},
    )

    assert enduser_response.status_code == 200, enduser_response.text
    quotation = enduser_response.json()["data"][0]
    assert quotation["quotation_code"] == quotation_code
    assert "id" not in quotation
    assert quotation["status"] == QuotationStatus.VIEWED.value
    db_session.refresh(enquiry)
    assert enquiry.status == EnquiryStatus.QUOTED
    assert quotation["hotels"] == []
    assert quotation["vehicles"] == []

    id_based_response = client.get(
        f"/api/v1/quotations/enquiry/{enquiry.id}",
        headers={"Authorization": f"Bearer {customer_token}"},
    )
    assert id_based_response.status_code == 422


def test_enduser_quotation_includes_linked_package_variant_and_destination(
    client,
    test_customer,
    db_session,
):
    destination = Destination(
        name="Thailand",
        slug="thailand-quotation-summary",
        is_domestic=False,
    )
    db_session.add(destination)
    db_session.flush()
    package = TourPackage(
        tour_code="THAI-SUMMARY",
        slug="thai-summary-package",
        title="Thailand Highlights",
        destination_id=destination.id,
        type=TourType.INTERNATIONAL,
    )
    db_session.add(package)
    db_session.flush()
    variant = TourVariant(
        package_id=package.id,
        slug="thai-summary-variant",
        name="Winter departure",
        valid_from=date(2026, 12, 1),
        valid_to=date(2027, 3, 31),
        duration_days=8,
        duration_nights=7,
        list_price=1000,
        selling_price=900,
    )
    db_session.add(variant)
    db_session.flush()
    enquiry = Enquiry(
        enquiry_code="ENQ-SUMMARY-001",
        customer_id=test_customer.id,
        enquiry_type=EnquiryType.FIXED_TOUR,
        channel=EnquiryChannel.WEBSITE,
    )
    db_session.add(enquiry)
    db_session.flush()
    quotation = Quotation(
        quotation_code="QT-SUMMARY-001",
        version=1,
        enquiry_id=enquiry.id,
        customer_id=test_customer.id,
        variant_id=variant.id,
        tour_name="Thailand Highlights",
        subtotal=900,
        discount_amount=0,
        tax_amount=0,
        total_amount=900,
        status=QuotationStatus.SENT,
    )
    db_session.add(quotation)
    db_session.commit()

    customer_token = create_access_token(
        subject=test_customer.id,
        role=AccountRole.CUSTOMER.value,
    )
    response = client.get(
        f"/api/v1/quotations/enquiry/{enquiry.enquiry_code}",
        headers={"Authorization": f"Bearer {customer_token}"},
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"][0]
    assert data["package"] == {"name": "Thailand Highlights"}
    assert data["variant"] == {"name": "Winter departure"}
    assert data["destination"] == {"name": "Thailand"}

    detail_response = client.get(
        f"/api/v1/quotations/{quotation.quotation_code}",
        headers={"Authorization": f"Bearer {customer_token}"},
    )
    assert detail_response.status_code == 200, detail_response.text
    detail_data = detail_response.json()["data"]
    assert detail_data["package"] == {"name": "Thailand Highlights"}
    assert detail_data["variant"] == {"name": "Winter departure"}
    assert detail_data["destination"] == {"name": "Thailand"}


def test_admin_quotation_pdf_endpoint_returns_downloadable_pdf(
    client,
    superadmin_auth_header,
    test_customer,
    db_session,
):
    enquiry = Enquiry(
        enquiry_code="ENQ-QUOT-PDF-001",
        customer_id=test_customer.id,
        enquiry_type=EnquiryType.FIXED_TOUR,
        channel=EnquiryChannel.WHATSAPP,
        status=EnquiryStatus.NEW,
        enquirer_name=test_customer.name,
        enquirer_phone=test_customer.mobile,
        enquirer_email=test_customer.email,
    )
    db_session.add(enquiry)
    db_session.commit()
    db_session.refresh(enquiry)

    create_response = client.post(
        "/api/v1/admin/quotations/",
        headers=superadmin_auth_header,
        json={"enquiry_id": str(enquiry.id)},
    )
    assert create_response.status_code == 201, create_response.text
    quotation = create_response.json()["data"]

    pdf_response = client.get(
        f"/api/v1/admin/quotations/{quotation['id']}/pdf",
        headers=superadmin_auth_header,
    )

    assert pdf_response.status_code == 200, pdf_response.text
    assert pdf_response.headers["content-type"] == "application/pdf"
    assert pdf_response.headers["content-disposition"] == (
        f'attachment; filename="{quotation["quotation_code"]}.pdf"'
    )
    assert pdf_response.content.startswith(b"%PDF-")


def test_quotation_and_booking_pipeline(client, superadmin_auth_header, test_customer, db_session):
    enquiry = Enquiry(
        enquiry_code="ENQ-QUOT-1001",
        customer_id=test_customer.id,
        enquiry_type=EnquiryType.FIXED_TOUR,
        channel=EnquiryChannel.WHATSAPP,
        status=EnquiryStatus.NEW,
        enquirer_name="John Traveler",
        enquirer_phone="+919876543210",
        enquirer_email="john@example.com",
    )
    db_session.add(enquiry)
    db_session.commit()
    db_session.refresh(enquiry)

    # 1. Create Quotation
    q_resp = client.post(
        "/api/v1/admin/quotations/",
        headers=superadmin_auth_header,
        json={
            "customer_id": str(test_customer.id),
            "enquiry_id": str(enquiry.id),
            "tour_name": "Sikkim 5N/6D Tour",
            "subtotal": 50000.0,
            "discount_amount": 5000.0,
            "tax_amount": 2250.0,
            "total_amount": 47250.0,
            "items": [
                {
                    "item_type": "other",
                    "name": "Gangtok Grand Hotel",
                    "quantity": 3,
                    "unit_price": 6000.0,
                    "total_price": 18000.0,
                },
                {
                    "item_type": "transfer",
                    "name": "Innova Crysta 5 Days",
                    "quantity": 1,
                    "unit_price": 20000.0,
                    "total_price": 20000.0,
                },
            ],
        },
    )
    assert q_resp.status_code == 201, q_resp.text
    quotation = db_session.query(Quotation).order_by(Quotation.created_at.desc()).first()
    quotation_id = quotation.id
    assert float(quotation.total_amount) == 47250.0

    # 2. Get Quotation
    get_q = client.get(f"/api/v1/admin/quotations/{quotation_id}", headers=superadmin_auth_header)
    assert get_q.status_code == 200
    assert len(get_q.json()["data"]["items"]) == 2

    # 3. Convert Quotation to Booking
    conv_resp = client.post(
        f"/api/v1/admin/quotations/{quotation_id}/convert",
        headers=superadmin_auth_header,
        json={
            "booking_type": "CUSTOM_PACKAGE",
            "notes": "Window seat preferred",
        },
    )
    assert conv_resp.status_code == 201, conv_resp.text
    booking = conv_resp.json()["data"]
    booking_id = booking["id"]
    assert booking["quotation_id"] == str(quotation_id)

    # 4. Add Traveler to Booking
    trav_resp = client.post(
        f"/api/v1/admin/bookings/{booking_id}/travellers",
        headers=superadmin_auth_header,
        json={
            "full_name": "Alice Traveler",
            "traveler_type": "ADULT",
            "gender": "FEMALE",
            "is_primary": True,
        },
    )
    assert trav_resp.status_code == 201, trav_resp.text

    # 5. Record Payment for Booking
    pay_resp = client.post(
        f"/api/v1/admin/bookings/{booking_id}/payments",
        headers=superadmin_auth_header,
        json={
            "amount": 20000.0,
            "payment_method": "UPI",
            "transaction_type": "PAYMENT",
            "status": "SUCCESS",
            "notes": "Advance payment",
        },
    )
    assert pay_resp.status_code == 201, pay_resp.text

    # 6. Check updated Booking details
    b_get = client.get(f"/api/v1/admin/bookings/{booking_id}", headers=superadmin_auth_header)
    assert b_get.status_code == 200
    b_data = b_get.json()["data"]
    assert float(b_data["paid_amount"]) == 20000.0
    assert len(b_data["travellers"]) == 1

    # 7. Check Dashboard Analytics
    dash_resp = client.get("/api/v1/admin/analytics/dashboard", headers=superadmin_auth_header)
    assert dash_resp.status_code == 200, dash_resp.text
    dash_data = dash_resp.json()["data"]
    assert "today" in dash_data
    assert "future_business" in dash_data
    assert "pipeline" in dash_data
    assert "current_year" in dash_data
    assert "current_month" in dash_data
    assert dash_data["today"]["new_bookings"] == 1
    assert float(dash_data["today"]["revenue"]) == 47250.0


def test_booking_payment_routes_record_list_and_prevent_duplicate_posts(
    client,
    superadmin_auth_header,
    test_customer,
    db_session,
):
    booking = Booking(
        booking_code="BK-PAY-HISTORY-001",
        customer_id=test_customer.id,
        booking_type=TourType.DOMESTIC,
        source=BookingSource.OFFLINE,
        status=BookingStatus.CONFIRMED,
        adult_count=1,
        child_count=0,
        senior_count=0,
        subtotal=Decimal("1000.00"),
        discount_amount=Decimal("0.00"),
        total_amount=Decimal("1000.00"),
        paid_amount=Decimal("0.00"),
        due_amount=Decimal("1000.00"),
        created_by=test_customer.id,
    )
    db_session.add(booking)
    db_session.commit()
    booking_id = booking.id
    payment_payload = {
        "amount": "250.00",
        "payment_method": "UPI",
        "transaction_type": "PAYMENT",
        "status": "SUCCESS",
        "transaction_id": "upi-payment-history-001",
        "notes": "Advance deposit",
        "paid_at": "2026-12-01T10:30:00+00:00",
    }

    invalid_type = client.post(
        f"/api/v1/admin/bookings/{booking_id}/payments",
        headers=superadmin_auth_header,
        json={**payment_payload, "transaction_type": "REFUND"},
    )
    assert invalid_type.status_code == 422

    first_payment = client.post(
        f"/api/v1/admin/bookings/{booking_id}/payments",
        headers=superadmin_auth_header,
        json=payment_payload,
    )
    assert first_payment.status_code == 201, first_payment.text
    payment_id = first_payment.json()["data"]["id"]
    assert first_payment.json()["data"]["amount"] == "250.00"
    assert first_payment.json()["data"]["status"] == "COMPLETED"

    duplicate_payment = client.post(
        f"/api/v1/admin/bookings/{booking_id}/payments",
        headers=superadmin_auth_header,
        json=payment_payload,
    )
    assert duplicate_payment.status_code == 201, duplicate_payment.text
    assert duplicate_payment.json()["data"]["id"] == payment_id

    history = client.get(
        f"/api/v1/admin/bookings/{booking_id}/payments?page=1&page_size=20",
        headers=superadmin_auth_header,
    )
    assert history.status_code == 200, history.text
    history_data = history.json()
    assert history_data["pagination"]["total_items"] == 1
    assert history_data["data"][0]["id"] == payment_id
    assert history_data["data"][0]["payment_method"] == "UPI"
    assert history_data["data"][0]["notes"] == "Advance deposit"

    invoice_response = client.get(
        f"/api/v1/admin/bookings/{booking_id}/invoice.pdf",
        headers=superadmin_auth_header,
    )
    assert invoice_response.status_code == 200, invoice_response.text
    assert invoice_response.headers["content-type"].startswith("application/pdf")
    assert invoice_response.headers["content-disposition"].endswith(f'{booking.booking_code}-invoice.pdf"')
    assert invoice_response.content.startswith(b"%PDF")
    invoice_text = "\n".join(
        page.extract_text() or ""
        for page in PdfReader(BytesIO(invoice_response.content)).pages
    )
    assert "Advance deposit" in invoice_text
    assert "upi-payment-history-001" in invoice_text

    mismatched_booking_id = client.post(
        f"/api/v1/admin/bookings/{booking_id}/payments",
        headers=superadmin_auth_header,
        json={**payment_payload, "booking_id": str(uuid.uuid4())},
    )
    assert mismatched_booking_id.status_code == 422

    other_booking = Booking(
        booking_code="BK-PAY-HISTORY-002",
        customer_id=test_customer.id,
        booking_type=TourType.DOMESTIC,
        source=BookingSource.OFFLINE,
        status=BookingStatus.CONFIRMED,
        adult_count=1,
        child_count=0,
        senior_count=0,
        subtotal=Decimal("1000.00"),
        discount_amount=Decimal("0.00"),
        total_amount=Decimal("1000.00"),
        paid_amount=Decimal("0.00"),
        due_amount=Decimal("1000.00"),
        created_by=test_customer.id,
    )
    db_session.add(other_booking)
    db_session.commit()
    reused_transaction_id = client.post(
        f"/api/v1/admin/bookings/{other_booking.id}/payments",
        headers=superadmin_auth_header,
        json=payment_payload,
    )
    assert reused_transaction_id.status_code == 409

    booking_details = client.get(
        f"/api/v1/admin/bookings/{booking_id}",
        headers=superadmin_auth_header,
    )
    assert booking_details.status_code == 200, booking_details.text
    assert booking_details.json()["data"]["paid_amount"] == "250.00"
    assert booking_details.json()["data"]["due_amount"] == "750.00"

    missing_history = client.get(
        f"/api/v1/admin/bookings/{uuid.uuid4()}/payments",
        headers=superadmin_auth_header,
    )
    assert missing_history.status_code == 404


def test_booking_detail_reconciles_paid_and_due_amounts_with_completed_payments(
    client,
    superadmin_auth_header,
    test_customer,
    db_session,
):
    booking = Booking(
        booking_code="BK-PAY-RECONCILE-01",
        customer_id=test_customer.id,
        booking_type=TourType.DOMESTIC,
        source=BookingSource.OFFLINE,
        status=BookingStatus.PARTIALLY_PAID,
        adult_count=3,
        child_count=0,
        senior_count=0,
        subtotal=Decimal("78000.00"),
        discount_amount=Decimal("0.00"),
        total_amount=Decimal("78000.00"),
        paid_amount=Decimal("15000.00"),
        due_amount=Decimal("63000.00"),
        created_by=test_customer.id,
    )
    db_session.add(booking)
    db_session.flush()
    transactions = [
        FinancialTransaction(
            transaction_code=f"FT-RECONCILE-{index}",
            transaction_type=FinancialTransactionType.INCOME,
            status=transaction_status,
            booking_id=booking.id,
            amount=amount,
            currency="INR",
            payment_method=PaymentMethod.CASH,
            category=FinancialTransactionCategory.BOOKING_PAYMENT,
            transaction_date=datetime(2026, 12, 24, 10, index, tzinfo=timezone.utc),
        )
        for index, amount, transaction_status in (
            (1, Decimal("15000.00"), FinancialTransactionStatus.COMPLETED),
            (2, Decimal("20000.00"), FinancialTransactionStatus.COMPLETED),
            (3, Decimal("5000.00"), FinancialTransactionStatus.PENDING),
        )
    ]
    db_session.add_all(transactions)
    db_session.commit()

    response = client.get(
        f"/api/v1/admin/bookings/{booking.id}",
        headers=superadmin_auth_header,
    )

    assert response.status_code == 200, response.text
    booking_data = response.json()["data"]
    assert booking_data["paid_amount"] == "35000.00"
    assert booking_data["due_amount"] == "43000.00"
    assert booking_data["status"] == BookingStatus.PARTIALLY_PAID.value

    invoice_response = client.get(
        f"/api/v1/admin/bookings/{booking.id}/invoice.pdf",
        headers=superadmin_auth_header,
    )
    assert invoice_response.status_code == 200, invoice_response.text
    invoice_text = "\n".join(
        page.extract_text() or ""
        for page in PdfReader(BytesIO(invoice_response.content)).pages
    )
    assert "INR 35,000.00" in invoice_text
    assert "INR 43,000.00" in invoice_text

    for payment, amount, other_reference in (
        (transactions[0], "INR 15,000.00", "FT-RECONCILE-2"),
        (transactions[1], "INR 20,000.00", "FT-RECONCILE-1"),
    ):
        receipt_response = client.get(
            f"/api/v1/admin/bookings/{booking.id}/payments/{payment.id}/receipt.pdf",
            headers=superadmin_auth_header,
        )
        assert receipt_response.status_code == 200, receipt_response.text
        assert receipt_response.headers["content-type"].startswith("application/pdf")
        receipt_text = "\n".join(
            page.extract_text() or ""
            for page in PdfReader(BytesIO(receipt_response.content)).pages
        )
        assert amount in receipt_text
        assert payment.transaction_code in receipt_text
        assert other_reference not in receipt_text

    pending_receipt_response = client.get(
        f"/api/v1/admin/bookings/{booking.id}/payments/{transactions[2].id}/receipt.pdf",
        headers=superadmin_auth_header,
    )
    assert pending_receipt_response.status_code == 409

    financial_payment_response = client.post(
        "/api/v1/admin/financial/transactions",
        headers=superadmin_auth_header,
        json={
            "transaction_type": "BOOKING_PAYMENT",
            "category": "booking_income",
            "booking_id": str(booking.id),
            "amount": "5000.00",
            "currency": "INR",
            "status": "COMPLETED",
        },
    )
    assert financial_payment_response.status_code == 201, financial_payment_response.text
    financial_payments = client.get(
        f"/api/v1/admin/financial/transactions?booking_id={booking.id}",
        headers=superadmin_auth_header,
    )
    assert financial_payments.status_code == 200, financial_payments.text
    financial_payment_id = next(
        payment["id"]
        for payment in financial_payments.json()["data"]
        if payment["amount"] == "5000.00"
    )
    updated_booking = client.get(
        f"/api/v1/admin/bookings/{booking.id}",
        headers=superadmin_auth_header,
    ).json()["data"]
    assert updated_booking["paid_amount"] == "40000.00"
    assert updated_booking["due_amount"] == "38000.00"

    update_payment_response = client.put(
        f"/api/v1/admin/financial/transactions/{financial_payment_id}",
        headers=superadmin_auth_header,
        json={"amount": "6000.00"},
    )
    assert update_payment_response.status_code == 200, update_payment_response.text
    updated_booking = client.get(
        f"/api/v1/admin/bookings/{booking.id}",
        headers=superadmin_auth_header,
    ).json()["data"]
    assert updated_booking["paid_amount"] == "41000.00"
    assert updated_booking["due_amount"] == "37000.00"

    delete_payment_response = client.delete(
        f"/api/v1/admin/financial/transactions/{financial_payment_id}",
        headers=superadmin_auth_header,
    )
    assert delete_payment_response.status_code == 200, delete_payment_response.text
    updated_booking = client.get(
        f"/api/v1/admin/bookings/{booking.id}",
        headers=superadmin_auth_header,
    ).json()["data"]
    assert updated_booking["paid_amount"] == "35000.00"
    assert updated_booking["due_amount"] == "43000.00"


def test_booking_payment_history_is_bounded_under_load(
    client,
    superadmin_auth_header,
    test_customer,
    db_session,
):
    booking = Booking(
        booking_code="BK-PAY-HISTORY-PERF",
        customer_id=test_customer.id,
        booking_type=TourType.DOMESTIC,
        source=BookingSource.OFFLINE,
        status=BookingStatus.FULLY_PAID,
        adult_count=1,
        child_count=0,
        senior_count=0,
        subtotal=Decimal("10000.00"),
        discount_amount=Decimal("0.00"),
        total_amount=Decimal("10000.00"),
        paid_amount=Decimal("10000.00"),
        due_amount=Decimal("0.00"),
        created_by=test_customer.id,
    )
    db_session.add(booking)
    db_session.flush()
    db_session.add_all(
        FinancialTransaction(
            transaction_code=f"FT-PERF-{index:05d}",
            transaction_type=FinancialTransactionType.INCOME,
            status=FinancialTransactionStatus.COMPLETED,
            customer_id=test_customer.id,
            booking_id=booking.id,
            amount=Decimal("10.00"),
            currency="INR",
            payment_method=PaymentMethod.UPI,
            category=FinancialTransactionCategory.BOOKING_PAYMENT,
            transaction_date=datetime(2026, 12, 1, 10, 30, tzinfo=timezone.utc),
        )
        for index in range(1000)
    )
    db_session.commit()

    started_at = perf_counter()
    response = client.get(
        f"/api/v1/admin/bookings/{booking.id}/payments?page=1&page_size=20",
        headers=superadmin_auth_header,
    )
    elapsed_ms = (perf_counter() - started_at) * 1000

    assert response.status_code == 200, response.text
    assert len(response.json()["data"]) == 20
    assert response.json()["pagination"]["total_items"] == 1000
    assert response.json()["pagination"]["total_pages"] == 50
    assert elapsed_ms < 1000
    print(f"Payment-history page (1,000 linked payments): {elapsed_ms:.1f} ms")


def test_customer_can_reject_owned_sent_quotation_with_reason(client, test_customer, db_session):
    other_customer = Account(
        account_code="CUST-REJECT-OTHER",
        name="Other Traveler",
        email="other-traveler@example.com",
        mobile="+919876543211",
        role=AccountRole.CUSTOMER,
        is_active=True,
    )
    db_session.add(other_customer)
    db_session.flush()

    quotations = []
    for index, customer in enumerate((test_customer, other_customer), start=1):
        enquiry = Enquiry(
            enquiry_code=f"ENQ-REJECT-{index:03d}",
            customer_id=customer.id,
            enquiry_type=EnquiryType.FIXED_TOUR,
            channel=EnquiryChannel.WHATSAPP,
            status=EnquiryStatus.QUOTED,
            enquirer_name=customer.name,
            enquirer_phone=customer.mobile,
            enquirer_email=customer.email,
        )
        db_session.add(enquiry)
        db_session.flush()
        quotation = Quotation(
            quotation_code=f"QT-REJECT-{index:03d}",
            version=1,
            enquiry_id=enquiry.id,
            customer_id=customer.id,
            tour_name="Sikkim Escape",
            subtotal=1000,
            discount_amount=0,
            tax_amount=0,
            total_amount=1000,
            status=QuotationStatus.SENT,
        )
        db_session.add(quotation)
        quotations.append(quotation)
    db_session.commit()

    token = create_access_token(subject=test_customer.id, role=AccountRole.CUSTOMER.value)
    headers = {"Authorization": f"Bearer {token}"}
    reason = "  The travel dates do not work for me.  "
    response = client.post(
        f"/api/v1/quotations/{quotations[0].quotation_code}/reject",
        headers=headers,
        json={"reason": reason},
    )

    assert response.status_code == 200, response.text
    assert response.json()["message"] == "Quotation rejected successfully."
    db_session.refresh(quotations[0])
    assert quotations[0].status == QuotationStatus.REJECTED
    assert quotations[0].rejected_reason == reason.strip()
    assert quotations[0].rejected_at is not None

    foreign_response = client.post(
        f"/api/v1/quotations/{quotations[1].quotation_code}/reject",
        headers=headers,
        json={"reason": "Not mine."},
    )
    assert foreign_response.status_code == 403

    invalid_reason_response = client.post(
        f"/api/v1/quotations/{quotations[1].quotation_code}/reject",
        headers=headers,
        json={"reason": "   "},
    )
    assert invalid_reason_response.status_code == 422


def test_customer_accepts_quotation_with_traveller_form(client, test_customer, db_session):
    enquiry = Enquiry(
        enquiry_code="ENQ-ACCEPT-001",
        customer_id=test_customer.id,
        enquiry_type=EnquiryType.FIXED_TOUR,
        channel=EnquiryChannel.WHATSAPP,
        status=EnquiryStatus.QUOTED,
        enquirer_name=test_customer.name,
        enquirer_phone=test_customer.mobile,
        enquirer_email=test_customer.email,
        adult_count=1,
        child_count=0,
        senior_count=0,
    )
    db_session.add(enquiry)
    db_session.flush()
    quotation = Quotation(
        quotation_code="QT-ACCEPT-001",
        version=1,
        enquiry_id=enquiry.id,
        customer_id=test_customer.id,
        tour_name="Sikkim Escape",
        subtotal=1000,
        discount_amount=0,
        tax_amount=0,
        total_amount=1000,
        status=QuotationStatus.SENT,
    )
    db_session.add(quotation)
    db_session.commit()

    token = create_access_token(subject=test_customer.id, role=AccountRole.CUSTOMER.value)
    response = client.post(
        f"/api/v1/quotations/{quotation.quotation_code}/accept",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "travellers": [
                {
                    "full_name": "John Traveler",
                    "gender": "MALE",
                    "date_of_birth": "1990-01-02",
                    "mobile": "+919876543210",
                    "email": "john@example.com",
                    "relationship_to_customer": "SELF",
                    "is_primary": True,
                }
            ]
        },
    )

    assert response.status_code == 200, response.text
    assert response.json()["message"] == "Quotation accepted and booking created successfully."
    db_session.refresh(quotation)
    assert quotation.status == QuotationStatus.ACCEPTED
    assert quotation.accepted_at is not None

    booking = db_session.query(Booking).filter_by(quotation_id=quotation.id).one()
    assert booking.customer_id == test_customer.id
    assert len(booking.travellers) == 1
    assert booking.travellers[0].full_name == "John Traveler"
    assert booking.travellers[0].is_primary is True


def test_quotation_hotel_vehicle_details_can_be_added_after_creation(
    client,
    superadmin_auth_header,
    test_customer,
    db_session,
):
    enquiry = Enquiry(
        enquiry_code="ENQ-LATER-DETAILS",
        customer_id=test_customer.id,
        enquiry_type=EnquiryType.FIXED_TOUR,
        channel=EnquiryChannel.WEBSITE,
    )
    db_session.add(enquiry)
    db_session.commit()

    create_response = client.post(
        "/api/v1/admin/quotations/",
        headers=superadmin_auth_header,
        json={
            "enquiry_id": str(enquiry.id),
            "tour_name": "Hotel and transport details later",
            "hotels": None,
            "vehicles": None,
            "items": [
                {"item_type": "hotel", "name": "Accommodation"},
                {"item_type": "transport", "name": "Ground transport"},
            ],
        },
    )
    assert create_response.status_code == 201, create_response.text
    quotation = db_session.query(Quotation).filter_by(enquiry_id=enquiry.id).one()
    quotation_id = quotation.id

    blank_details_response = client.get(
        f"/api/v1/admin/quotations/{quotation_id}",
        headers=superadmin_auth_header,
    )
    assert blank_details_response.status_code == 200, blank_details_response.text
    assert blank_details_response.json()["data"]["hotels"] == []
    assert blank_details_response.json()["data"]["vehicles"] == []

    update_response = client.patch(
        f"/api/v1/admin/quotations/{quotation_id}",
        headers=superadmin_auth_header,
        json={
            "hotels": [
                {
                    "hotel_name": "Hotel Jagdamba",
                    "check_in": "2026-12-01T00:00:00Z",
                    "check_out": "2026-12-03T00:00:00Z",
                    "nights": 2,
                }
            ],
            "vehicles": [
                {
                    "vehicle_name": "Innova",
                    "vehicle_type": "Tempo",
                    "start_date": "2026-12-01T00:00:00Z",
                    "end_date": "2026-12-03T00:00:00Z",
                    "rental_minutes": 60,
                }
            ],
        },
    )
    assert update_response.status_code == 200, update_response.text

    detail_response = client.get(
        f"/api/v1/admin/quotations/{quotation_id}",
        headers=superadmin_auth_header,
    )
    assert detail_response.status_code == 200, detail_response.text
    assert detail_response.json()["data"]["hotels"][0]["hotel_name"] == "Hotel Jagdamba"
    assert detail_response.json()["data"]["vehicles"][0]["vehicle_name"] == "Innova"


def test_admin_quotation_send_marks_status_sent(client, superadmin_auth_header, test_customer, db_session, monkeypatch):
    enquiry = Enquiry(
        enquiry_code="ENQ-1002",
        customer_id=test_customer.id,
        enquiry_type=EnquiryType.FIXED_TOUR,
        channel=EnquiryChannel.WHATSAPP,
        status=EnquiryStatus.NEW,
        enquirer_name="Maria Traveler",
        enquirer_phone="+919876543211",
        enquirer_email="maria@example.com",
    )
    db_session.add(enquiry)
    db_session.commit()
    db_session.refresh(enquiry)

    create_resp = client.post(
        "/api/v1/admin/quotations/",
        headers=superadmin_auth_header,
        json={
            "customer_id": str(test_customer.id),
            "enquiry_id": str(enquiry.id),
            "tour_name": "Goa Escape",
            "subtotal": 18000.0,
            "discount_amount": 500.0,
            "tax_amount": 700.0,
            "total_amount": 18200.0,
            "items": [
                {
                    "item_type": "other",
                    "name": "Beach Resort Stay",
                    "quantity": 2,
                    "unit_price": 7000.0,
                    "total_price": 14000.0,
                }
            ],
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    quotation = db_session.query(Quotation).order_by(Quotation.created_at.desc()).first()

    async def fake_email_quotation(self, quotation_id, recipient_email):
        return "https://example.com/quotation.pdf"

    monkeypatch.setattr("app.services.quotation_service.QuotationService.email_quotation", fake_email_quotation)

    send_resp = client.post(
        f"/api/v1/admin/quotations/{quotation.id}/send",
        headers=superadmin_auth_header,
        json={"recipient_email": "customer@example.com"},
    )
    assert send_resp.status_code == 200, send_resp.text
    db_session.refresh(quotation)
    assert quotation.status == QuotationStatus.SENT


def test_admin_quotation_update_and_status_flow(client, superadmin_auth_header, test_customer, db_session):
    enquiry = Enquiry(
        enquiry_code="ENQ-1001",
        customer_id=test_customer.id,
        enquiry_type=EnquiryType.FIXED_TOUR,
        channel=EnquiryChannel.WHATSAPP,
        status=EnquiryStatus.NEW,
        enquirer_name="John Traveler",
        enquirer_phone="+919876543210",
        enquirer_email="john@example.com",
    )
    db_session.add(enquiry)
    db_session.commit()
    db_session.refresh(enquiry)

    create_resp = client.post(
        "/api/v1/admin/quotations/",
        headers=superadmin_auth_header,
        json={
            "customer_id": str(test_customer.id),
            "enquiry_id": str(enquiry.id),
            "tour_name": "Kerala Wellness Tour",
            "subtotal": 25000.0,
            "discount_amount": 1000.0,
            "tax_amount": 1200.0,
            "total_amount": 25200.0,
            "items": [
                {
                    "item_type": "other",
                    "name": "Tea Valley Resort",
                    "quantity": 2,
                    "unit_price": 8000.0,
                    "total_price": 16000.0,
                }
            ],
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    quotation = db_session.query(Quotation).order_by(Quotation.created_at.desc()).first()
    quotation_id = quotation.id
    db_session.refresh(enquiry)
    assert enquiry.status == EnquiryStatus.NEW

    update_resp = client.patch(
        f"/api/v1/admin/quotations/{quotation_id}",
        headers=superadmin_auth_header,
        json={"tour_name": "Kerala Wellness Deluxe Tour", "total_amount": 26000.0},
    )
    assert update_resp.status_code == 200, update_resp.text
    assert update_resp.json()["message"] == "User updated successfully." or update_resp.json()["message"] == "Quotation updated successfully."

    status_resp = client.patch(
        f"/api/v1/admin/quotations/{quotation_id}/status",
        headers=superadmin_auth_header,
        json={"status": "SENT"},
    )
    assert status_resp.status_code == 200, status_resp.text
    assert status_resp.json()["message"] in {"User updated successfully.", "Quotation updated successfully."}
    db_session.refresh(enquiry)
    assert enquiry.status == EnquiryStatus.QUOTED

    for disallowed_status in (
        QuotationStatus.VIEWED,
        QuotationStatus.ACCEPTED,
        QuotationStatus.REJECTED,
        QuotationStatus.EXPIRED,
    ):
        disallowed_response = client.patch(
            f"/api/v1/admin/quotations/{quotation_id}/status",
            headers=superadmin_auth_header,
            json={"status": disallowed_status.value},
        )
        assert disallowed_response.status_code == 409, disallowed_response.text

    cancel_response = client.patch(
        f"/api/v1/admin/quotations/{quotation_id}/status",
        headers=superadmin_auth_header,
        json={"status": QuotationStatus.CANCELLED.value},
    )
    assert cancel_response.status_code == 200, cancel_response.text

    locked_update = client.patch(
        f"/api/v1/admin/quotations/{quotation_id}",
        headers=superadmin_auth_header,
        json={"tour_name": "This update should be blocked"},
    )
    assert locked_update.status_code == 409, locked_update.text


def test_due_sent_quotations_expire_without_expiring_drafts_or_future_quotes(
    test_customer,
    db_session,
):
    enquiry = Enquiry(
        enquiry_code="ENQ-EXPIRE-AUTO",
        customer_id=test_customer.id,
        enquiry_type=EnquiryType.FIXED_TOUR,
        channel=EnquiryChannel.WEBSITE,
    )
    db_session.add(enquiry)
    db_session.flush()

    cutoff = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)
    quotations = [
        Quotation(
            quotation_code=f"QT-EXPIRE-{index}",
            version=index,
            enquiry_id=enquiry.id,
            customer_id=test_customer.id,
            tour_name="Expiry test",
            subtotal=100,
            discount_amount=0,
            tax_amount=0,
            total_amount=100,
            status=status,
            valid_until=valid_until,
        )
        for index, (status, valid_until) in enumerate(
            (
                (QuotationStatus.SENT, datetime(2026, 11, 26, 11, 59, tzinfo=timezone.utc)),
                (QuotationStatus.VIEWED, datetime(2026, 11, 26, 11, 59, tzinfo=timezone.utc)),
                (QuotationStatus.DRAFT, datetime(2026, 11, 26, 11, 59, tzinfo=timezone.utc)),
                (QuotationStatus.SENT, datetime(2026, 11, 26, 12, 1, tzinfo=timezone.utc)),
            ),
            start=1,
        )
    ]
    db_session.add_all(quotations)
    db_session.commit()

    expired_count = QuotationService(db_session).expire_due_quotations(now=cutoff)

    assert expired_count == 2
    for quotation, expected_status in zip(
        quotations,
        (
            QuotationStatus.EXPIRED,
            QuotationStatus.EXPIRED,
            QuotationStatus.DRAFT,
            QuotationStatus.SENT,
        ),
    ):
        db_session.refresh(quotation)
        assert quotation.status == expected_status


def test_completed_quotation_booking_closes_enquiry_for_customer(
    client,
    test_customer,
    superadmin_auth_header,
    db_session,
):
    enquiry = Enquiry(
        enquiry_code="ENQ-CLOSE-001",
        customer_id=test_customer.id,
        enquiry_type=EnquiryType.FIXED_TOUR,
        channel=EnquiryChannel.WEBSITE,
        status=EnquiryStatus.QUOTED,
    )
    db_session.add(enquiry)
    db_session.flush()
    quotation = Quotation(
        quotation_code="QT-CLOSE-ON-COMPLETE",
        version=1,
        enquiry_id=enquiry.id,
        customer_id=test_customer.id,
        tour_name="Completed booking test",
        subtotal=100,
        discount_amount=0,
        tax_amount=0,
        total_amount=100,
        status=QuotationStatus.SENT,
    )
    db_session.add(quotation)
    db_session.commit()

    conversion_response = client.post(
        f"/api/v1/admin/quotations/{quotation.id}/convert",
        headers=superadmin_auth_header,
        json={},
    )
    assert conversion_response.status_code == 201, conversion_response.text
    booking_id = conversion_response.json()["data"]["id"]
    db_session.refresh(quotation)
    db_session.refresh(enquiry)
    assert quotation.status == QuotationStatus.ACCEPTED
    assert enquiry.status == EnquiryStatus.CONVERTED

    customer_token = create_access_token(
        subject=test_customer.id,
        role=AccountRole.CUSTOMER.value,
    )
    customer_quotations = client.get(
        f"/api/v1/quotations/enquiry/{enquiry.enquiry_code}",
        headers={"Authorization": f"Bearer {customer_token}"},
    )
    assert customer_quotations.status_code == 200, customer_quotations.text
    assert customer_quotations.json()["data"][0]["status"] == QuotationStatus.ACCEPTED.value

    BookingService(db_session).update_booking_status(
        uuid.UUID(booking_id),
        BookingStatus.COMPLETED,
    )
    db_session.refresh(enquiry)
    assert enquiry.status == EnquiryStatus.CLOSED

    response = client.get(
        "/api/v1/enquiries",
        headers={"Authorization": f"Bearer {customer_token}"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"][0]["status"] == EnquiryStatus.CLOSED.value


def test_admin_quotation_enquiries_only_returns_without_open_latest_quotation(
    client,
    superadmin_auth_header,
    db_session,
):
    terminal_statuses = (
        QuotationStatus.REJECTED,
        QuotationStatus.EXPIRED,
        QuotationStatus.CANCELLED,
    )
    eligible_enquiries = [
        Enquiry(
            enquiry_code=f"ENQ-QELIG-{quotation_status.value}",
            enquiry_type=EnquiryType.FIXED_TOUR,
            channel=EnquiryChannel.WEBSITE,
            status=(
                EnquiryStatus.NEW,
                EnquiryStatus.IN_PROGRESS,
                EnquiryStatus.QUOTED,
            )[index],
            enquirer_name=f"Eligible {quotation_status.value}",
        )
        for index, quotation_status in enumerate(terminal_statuses)
    ]
    no_quotation = Enquiry(
        enquiry_code="ENQ-QELIG-NOQUOTE",
        enquiry_type=EnquiryType.FIXED_TOUR,
        channel=EnquiryChannel.WEBSITE,
        status=EnquiryStatus.CLOSED,
    )
    wrong_quotation_status = Enquiry(
        enquiry_code="ENQ-QELIG-DRAFT",
        enquiry_type=EnquiryType.FIXED_TOUR,
        channel=EnquiryChannel.WEBSITE,
        status=EnquiryStatus.IN_PROGRESS,
    )
    sent_quotation = Enquiry(
        enquiry_code="ENQ-QELIG-SENT",
        enquiry_type=EnquiryType.FIXED_TOUR,
        channel=EnquiryChannel.WEBSITE,
        status=EnquiryStatus.NEW,
    )
    viewed_quotation = Enquiry(
        enquiry_code="ENQ-QELIG-VIEWED",
        enquiry_type=EnquiryType.FIXED_TOUR,
        channel=EnquiryChannel.WEBSITE,
        status=EnquiryStatus.NEW,
    )
    accepted_quotation = Enquiry(
        enquiry_code="ENQ-QELIG-ACCEPTED",
        enquiry_type=EnquiryType.FIXED_TOUR,
        channel=EnquiryChannel.WEBSITE,
        status=EnquiryStatus.NEW,
    )
    superseded_rejection = Enquiry(
        enquiry_code="ENQ-QELIG-SUPERSEDED",
        enquiry_type=EnquiryType.FIXED_TOUR,
        channel=EnquiryChannel.WEBSITE,
        status=EnquiryStatus.NEW,
    )
    enquiries = [
        *eligible_enquiries,
        no_quotation,
        wrong_quotation_status,
        sent_quotation,
        viewed_quotation,
        accepted_quotation,
        superseded_rejection,
    ]
    db_session.add_all(enquiries)
    db_session.flush()

    def quotation(code, enquiry, quotation_status, version=1):
        return Quotation(
            quotation_code=code,
            version=version,
            enquiry_id=enquiry.id,
            tour_name="Sample tour",
            subtotal=1000,
            discount_amount=0,
            tax_amount=0,
            total_amount=1000,
            status=quotation_status,
        )

    quotation_records = [
        quotation(
            f"QT-QELIG-{quotation_status.value}",
            eligible_enquiries[index],
            quotation_status,
        )
        for index, quotation_status in enumerate(terminal_statuses)
    ]
    quotation_records.extend(
        [
            quotation("QT-QELIG-DRAFT", wrong_quotation_status, QuotationStatus.DRAFT),
            quotation("QT-QELIG-SENT", sent_quotation, QuotationStatus.SENT),
            quotation("QT-QELIG-VIEWED", viewed_quotation, QuotationStatus.VIEWED),
            quotation("QT-QELIG-ACCEPTED", accepted_quotation, QuotationStatus.ACCEPTED),
            quotation("QT-QELIG-SUPERSEDED-V1", superseded_rejection, QuotationStatus.REJECTED),
            quotation("QT-QELIG-SUPERSEDED-V2", superseded_rejection, QuotationStatus.SENT, version=2),
        ]
    )
    db_session.add_all(quotation_records)
    db_session.commit()

    response = client.get(
        "/api/v1/admin/quotations/enquiries",
        headers=superadmin_auth_header,
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["success"] is True
    assert payload["message"] == "Enquiries fetched successfully."
    assert {item["id"] for item in payload["data"]} == {
        str(enquiry.id) for enquiry in [*eligible_enquiries, no_quotation]
    }
    assert payload["pagination"] == {
        "current_page": 1,
        "page_size": 100,
        "total_items": 4,
        "total_pages": 1,
        "has_next": False,
        "has_previous": False,
    }
    assert set(payload["data"][0]) == {
        "enquiry_type",
        "channel",
        "package_id",
        "variant_id",
        "message",
        "id",
        "enquiry_code",
        "visitor_id",
        "customer_id",
        "destination_id",
        "status",
        "enquirer_name",
        "enquirer_phone",
        "enquirer_email",
        "hotel_category",
        "room_type",
        "vehicle_type",
        "travel_date",
        "travel_duration_day",
        "travel_duration_night",
        "adult_count",
        "child_count",
        "senior_count",
        "room_count",
        "vehicle_count",
        "meal_plan",
        "budget_min",
        "budget_max",
        "special_requirements",
        "created_at",
        "updated_at",
    }
    assert "lead" not in payload["data"][0]


def test_admin_quotation_enquiries_supports_pagination(
    client,
    superadmin_auth_header,
    db_session,
):
    for index in range(2):
        enquiry = Enquiry(
            enquiry_code=f"ENQ-QPAGE-{index}",
            enquiry_type=EnquiryType.FIXED_TOUR,
            channel=EnquiryChannel.WEBSITE,
            status=EnquiryStatus.NEW,
        )
        db_session.add(enquiry)
        db_session.flush()
        db_session.add(
            Quotation(
                quotation_code=f"QT-QPAGE-{index}",
                version=1,
                enquiry_id=enquiry.id,
                tour_name="Sample tour",
                subtotal=1000,
                discount_amount=0,
                tax_amount=0,
                total_amount=1000,
                status=QuotationStatus.REJECTED,
            )
        )
    db_session.commit()

    response = client.get(
        "/api/v1/admin/quotations/enquiries?page=2&page_size=1",
        headers=superadmin_auth_header,
    )

    assert response.status_code == 200, response.text
    assert len(response.json()["data"]) == 1
    assert response.json()["pagination"] == {
        "current_page": 2,
        "page_size": 1,
        "total_items": 2,
        "total_pages": 2,
        "has_next": False,
        "has_previous": True,
    }


def test_admin_cannot_create_another_quotation_until_latest_is_terminal(
    client,
    superadmin_auth_header,
    db_session,
):
    enquiry = Enquiry(
        enquiry_code="ENQ-QLOCK-001",
        enquiry_type=EnquiryType.FIXED_TOUR,
        channel=EnquiryChannel.WEBSITE,
        status=EnquiryStatus.CLOSED,
    )
    db_session.add(enquiry)
    db_session.commit()

    payload = {
        "enquiry_id": str(enquiry.id),
        "tour_name": "Quotation lock test",
    }
    create_response = client.post(
        "/api/v1/admin/quotations/",
        headers=superadmin_auth_header,
        json=payload,
    )
    assert create_response.status_code == 201, create_response.text

    for quotation_status in (
        QuotationStatus.DRAFT,
        QuotationStatus.SENT,
        QuotationStatus.VIEWED,
        QuotationStatus.ACCEPTED,
    ):
        latest = (
            db_session.query(Quotation)
            .filter_by(enquiry_id=enquiry.id)
            .order_by(Quotation.version.desc())
            .first()
        )
        latest.status = quotation_status
        db_session.commit()

        blocked_response = client.post(
            "/api/v1/admin/quotations/",
            headers=superadmin_auth_header,
            json=payload,
        )
        assert blocked_response.status_code == 409, blocked_response.text

    latest.status = QuotationStatus.REJECTED
    db_session.commit()
    retry_response = client.post(
        "/api/v1/admin/quotations/",
        headers=superadmin_auth_header,
        json=payload,
    )
    assert retry_response.status_code == 201, retry_response.text
