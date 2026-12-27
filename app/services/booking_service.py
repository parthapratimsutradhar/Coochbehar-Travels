import asyncio
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import uuid
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.enums import (
    BookingSource,
    BookingStatus,
    CostItemType,
    EnquiryStatus,
    FinancialTransactionStatus,
    LeadSource,
    PaymentStatus,
    TourType,
)
from app.models.account import Account
from app.models.booking import Booking
from app.models.enquiry import Enquiry
from app.models.trip_items import TripItem
from app.models.trip_hotel import TripHotel
from app.models.trip_vehicle import TripVehicle
from app.models.destination import Destination
from app.repository.booking_repo import BookingRepository
from app.repository.customer_repo import CustomerRepository
from app.services.financial_service import FinancialService
from app.services.financial_transaction_service import FinancialTransactionService
from app.services.socket_service import emit_enquiry_status_updated
from app.email.service import EmailService
from app.email.templates.booking import render_booking_email
from app.services.booking_pdf_service import (
    build_booking_payment_receipt_pdf,
    build_booking_pdf,
    build_booking_invoice_pdf,
    build_booking_voucher_pdf,
    generate_and_upload_booking_pdf,
)
from app.services.payment_service import PaymentService
from app.utils.booking_traveller import ensure_unique_booking_travellers
from app.schemas.booking import (
    BookingDetailResponse,
    BookingResponse,
    BookingTravelerCreate,
    BookingTravelerUpdate,
    OfflineBookingCreate,
    OnlineBookingCreate,
)
from app.schemas.quotation import QuotationHotelCreate, QuotationVehicleCreate


class BookingService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.booking_repo = BookingRepository(db)
        self.customer_repo = CustomerRepository(db)

    def _resolve_booking_travel_fields(
        self,
        payload: OfflineBookingCreate | OnlineBookingCreate,
    ) -> tuple[uuid.UUID | None, date | None, date | None, TourType, uuid.UUID | None, uuid.UUID | None]:
        package, variant, enquiry, departure = self.booking_repo.get_booking_reference_data(
            package_id=payload.package_id,
            variant_id=payload.variant_id,
            enquiry_id=payload.enquiry_id,
            departure_id=payload.departure_id,
        )

        destination_id = payload.destination_id
        if destination_id is None and package is not None:
            destination_id = package.destination_id
        if destination_id is None and enquiry is not None:
            destination_id = enquiry.destination_id

        departure_date = payload.departure_date
        if departure_date is None and departure is not None:
            departure_date = departure.departure_date
        if departure_date is None and enquiry is not None:
            departure_date = enquiry.travel_date

        return_date = payload.return_date
        if return_date is None and departure is not None:
            return_date = departure.return_date
        if return_date is None and departure_date is not None:
            if enquiry is not None and enquiry.travel_duration_day:
                return_date = departure_date + timedelta(days=enquiry.travel_duration_day - 1)
            elif enquiry is not None and enquiry.travel_duration_night is not None:
                return_date = departure_date + timedelta(days=enquiry.travel_duration_night)
            elif variant is not None and variant.duration_days > 0:
                return_date = departure_date + timedelta(days=variant.duration_days - 1)

        destination = self.db.get(Destination, destination_id) if destination_id else None
        booking_type = (
            package.type
            if package
            else TourType.DOMESTIC if destination is None or destination.is_domestic else TourType.INTERNATIONAL
        )
        return (
            destination_id,
            departure_date,
            return_date,
            booking_type,
            package.id if package else payload.package_id or (enquiry.package_id if enquiry else None),
            variant.id if variant else payload.variant_id or (enquiry.variant_id if enquiry else None),
        )

    def create_offline_booking(
        self,
        payload: OfflineBookingCreate,
        staff_user: Account,
        idempotency_key: str | None = None,
    ) -> Booking:
        destination_id, departure_date, return_date, booking_type, package_id, variant_id = (
            self._resolve_booking_travel_fields(payload)
        )
        primary_traveler = payload.travellers[0] if payload.travellers else None
        customer = None

        if payload.customer_id:
            customer = self.customer_repo.get_by_id(payload.customer_id)

        if not customer and primary_traveler is not None:
            if primary_traveler.mobile:
                customer = self.customer_repo.get_by_mobile(primary_traveler.mobile)
            if not customer and primary_traveler.email:
                customer = self.customer_repo.get_by_email(primary_traveler.email)

        if not customer and primary_traveler is not None:
            customer = self.customer_repo.create_customer(
                name=primary_traveler.full_name,
                mobile=primary_traveler.mobile,
                email=primary_traveler.email,
                source=LeadSource.OFFLINE,
            )

        if customer is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="A customer must be supplied either directly or via the first traveller record.",
            )

        if idempotency_key:
            existing = self.booking_repo.get_by_idempotency_key(customer.id, idempotency_key)
            if existing is not None:
                return existing

        booking_code = f"BK-OFF-{uuid.uuid4().hex[:6].upper()}"
        offer_id = payload.tour_offer_id
        total_amount = payload.total_selling_price
        advance = min(payload.advance_received, total_amount)
        due_amount = max(Decimal(0), total_amount - advance)

        status_val = (
            BookingStatus.FULLY_PAID
            if due_amount == Decimal(0) and advance > Decimal(0)
            else (BookingStatus.PARTIALLY_PAID if advance > Decimal(0) else BookingStatus.CONFIRMED)
        )

        booking_data = {
            "booking_code": booking_code,
            "idempotency_key": idempotency_key,
            "customer_id": customer.id,
            "enquiry_id": payload.enquiry_id,
            "quotation_id": payload.quotation_id,
            "offer_id": offer_id,
            "package_id": package_id,
            "variant_id": variant_id,
            "departure_id": payload.departure_id,
            "destination_id": destination_id,
            "departure_date": departure_date,
            "return_date": return_date,
            "booking_type": booking_type,
            "source": payload.source or BookingSource.OFFLINE,
            "sales_account_id": payload.sales_account_id or staff_user.id,
            "status": status_val,
            "adult_count": payload.adult_count,
            "child_count": payload.child_count,
            "senior_count": payload.senior_count,
            "subtotal": total_amount,
            "discount_amount": Decimal(0),
            "total_amount": total_amount,
            "paid_amount": advance,
            "due_amount": due_amount,
            "notes": payload.special_notes,
            "created_by": staff_user.id,
        }

        travellers_data = [traveller.model_dump(exclude_none=True) for traveller in payload.travellers]

        cost_items = payload.items
        hotel_item_count = sum(item.item_type == CostItemType.HOTEL for item in cost_items)
        vehicle_item_count = sum(
            item.item_type in {CostItemType.TRANSPORT, CostItemType.TRANSFER}
            for item in cost_items
        )
        if len(payload.hotels) > hotel_item_count:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Hotel details can only be supplied for hotel booking items.",
            )
        if len(payload.vehicles) > vehicle_item_count:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Vehicle details can only be supplied for transport or transfer booking items.",
            )

        itinerary_data = [day.model_dump(exclude_none=True) for day in payload.itinerary]
        if departure_date or return_date:
            itinerary_dates = {
                day["date"].date() if isinstance(day.get("date"), datetime) else day.get("date")
                for day in itinerary_data
                if day.get("date") is not None
            }
            date_labels = (
                (departure_date, "Departure Day"),
                (return_date, "Return Day"),
            )
            next_day_number = max((day["day_number"] for day in itinerary_data), default=0) + 1
            next_sort_order = max((day["sort_order"] for day in itinerary_data), default=-1) + 1
            for travel_day, title in date_labels:
                if travel_day is not None and travel_day not in itinerary_dates:
                    itinerary_data.append(
                        {
                            "day_number": next_day_number,
                            "date": datetime.combine(travel_day, time.min, tzinfo=timezone.utc),
                            "title": title,
                            "sort_order": next_sort_order,
                        }
                    )
                    itinerary_dates.add(travel_day)
                    next_day_number += 1
                    next_sort_order += 1

        booking = self.booking_repo.create(
            booking_data,
            travellers=travellers_data,
            items=[item.model_dump(exclude_none=True) for item in cost_items],
            hotels=[hotel.model_dump(exclude_none=True) for hotel in payload.hotels],
            vehicles=[vehicle.model_dump(exclude_none=True) for vehicle in payload.vehicles],
            itinerary=itinerary_data,
            commit=False,
        )
        from app.services.tour_points_service import TourPointsService
        TourPointsService(self.db).award_booking_points(booking)
        self.db.commit()
        self.db.refresh(booking)

        # 2. Record advance payment if present
        if advance > Decimal(0):
            self.db.commit()
            FinancialService(self.db).record_booking_payment(
                booking_id=booking.id,
                customer_id=booking.customer_id,
                amount=advance,
                currency="INR",
                payment_method=payload.payment_mode,
                payment_status=PaymentStatus.SUCCESS,
                gateway=None,
                gateway_transaction_id=None,
                external_reference=f"offline-booking-advance:{booking.id}",
                description=f"Initial advance payment for offline booking {booking_code}",
                recorded_by_account_id=staff_user.id,
                transaction_date=None,
            )

        return booking

    def create_online_booking(self, payload: OnlineBookingCreate, customer: Account) -> Booking:
        destination_id, departure_date, return_date, booking_type, package_id, variant_id = (
            self._resolve_booking_travel_fields(payload)
        )
        booking_code = f"BK-{uuid.uuid4().hex[:8].upper()}"
        booking_data = {
            "booking_code": booking_code,
            "customer_id": customer.id,
            "enquiry_id": payload.enquiry_id,
            "quotation_id": payload.quotation_id,
            "package_id": package_id,
            "variant_id": variant_id,
            "departure_id": payload.departure_id,
            "destination_id": destination_id,
            "departure_date": departure_date,
            "return_date": return_date,
            "booking_type": booking_type,
            "source": payload.source or BookingSource.WEBSITE,
            "status": BookingStatus.TENTATIVE,
            "adult_count": payload.adult_count,
            "child_count": payload.child_count,
            "senior_count": payload.senior_count,
            "subtotal": Decimal(0),
            "discount_amount": Decimal(0),
            "total_amount": Decimal(0),
            "paid_amount": Decimal(0),
            "due_amount": Decimal(0),
            "notes": payload.notes,
            "created_by": customer.id,
        }
        travellers_data = [t.model_dump() for t in payload.travellers]
        return self.booking_repo.create(booking_data, travellers=travellers_data)

    def get_booking(self, booking_id: uuid.UUID) -> Booking:
        booking = self.booking_repo.get_by_id(booking_id)
        if not booking:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booking not found.")
        return booking

    def _create_booking_trip_item(
        self,
        booking: Booking,
        item_type: CostItemType,
        name: str,
        quantity: int,
    ) -> TripItem:
        item = TripItem(
            booking_id=booking.id,
            item_type=item_type,
            name=name,
            quantity=quantity,
            unit_price=Decimal(0),
            total_price=Decimal(0),
            sort_order=max((trip_item.sort_order for trip_item in booking.trip_items), default=-1) + 1,
        )
        self.db.add(item)
        self.db.flush()
        return item

    def upsert_booking_hotel_details(
        self,
        booking_id: uuid.UUID,
        trip_item_id: uuid.UUID | None,
        payload: QuotationHotelCreate,
    ) -> TripHotel:
        booking = self.get_booking(booking_id)
        item = (
            self._create_booking_trip_item(
                booking,
                CostItemType.HOTEL,
                payload.hotel_name,
                payload.room_count,
            )
            if trip_item_id is None
            else next((item for item in booking.trip_items if item.id == trip_item_id), None)
        )
        if item is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Trip item not found.")
        if item.item_type != CostItemType.HOTEL:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Hotel details can only be added to a hotel trip item.",
            )

        values = payload.model_dump()
        hotel = item.hotel
        if hotel is None:
            hotel = TripHotel(trip_item_id=item.id, **values)
            item.hotel = hotel
            self.db.add(hotel)
        else:
            for field, value in values.items():
                setattr(hotel, field, value)
        self.db.commit()
        self.db.refresh(hotel)
        return hotel

    def upsert_booking_vehicle_details(
        self,
        booking_id: uuid.UUID,
        trip_item_id: uuid.UUID | None,
        payload: QuotationVehicleCreate,
    ) -> TripVehicle:
        booking = self.get_booking(booking_id)
        item = (
            self._create_booking_trip_item(
                booking,
                CostItemType.TRANSPORT,
                payload.vehicle_name,
                payload.quantity,
            )
            if trip_item_id is None
            else next((item for item in booking.trip_items if item.id == trip_item_id), None)
        )
        if item is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Trip item not found.")
        if item.item_type not in {CostItemType.TRANSPORT, CostItemType.TRANSFER}:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Vehicle details can only be added to a transport or transfer trip item.",
            )

        values = payload.model_dump()
        vehicle = item.vehicle
        if vehicle is None:
            vehicle = TripVehicle(trip_item_id=item.id, **values)
            item.vehicle = vehicle
            self.db.add(vehicle)
        else:
            for field, value in values.items():
                setattr(vehicle, field, value)
        self.db.commit()
        self.db.refresh(vehicle)
        return vehicle

    def get_booking_detail(
        self,
        booking_id: uuid.UUID,
        customer_id: uuid.UUID | None = None,
    ) -> BookingDetailResponse:
        booking = self.get_booking(booking_id)
        if customer_id is not None and booking.customer_id != customer_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booking not found.")
        FinancialTransactionService(self.db).reconcile_booking_financials({booking.id}, commit=True)
        costs = list(booking.trip_items)
        total_costs = sum((c.total_price for c in costs), Decimal(0))
        gross_profit = booking.total_amount - total_costs
        margin = (
            round(float((gross_profit / booking.total_amount) * 100), 2)
            if booking.total_amount > Decimal(0)
            else 0.0
        )

        detail = BookingDetailResponse.model_validate(booking)
        detail.gross_profit = gross_profit
        detail.profit_margin = margin
        return detail

    def list_all_bookings(
        self,
        page: int = 1,
        page_size: int = 20,
        customer_id: uuid.UUID | None = None,
        month: int | None = None,
        year: int | None = None,
        status: BookingStatus | None = None,
        source: BookingSource | None = None,
        search: str | None = None,
    ) -> dict:
        items, total = self.booking_repo.list_all(
            page=page,
            page_size=page_size,
            customer_id=customer_id,
            month=month,
            year=year,
            status=status,
            source=source,
            search=search,
        )
        total_pages = (total + page_size - 1) // page_size if total else 0
        return {
            "items": items,
            "page": page,
            "page_size": page_size,
            "total_items": total,
            "total_pages": total_pages,
        }

    def list_my_bookings(
        self,
        customer_id: uuid.UUID,
        page: int = 1,
        page_size: int = 20,
        month: int | None = None,
        year: int | None = None,
        status: BookingStatus | None = None,
    ) -> tuple[list[Booking], int]:
        return self.booking_repo.list_for_customer(
            customer_id=customer_id,
            page=page,
            page_size=page_size,
            month=month,
            year=year,
            status=status,
        )

    def update_booking_status(
        self,
        booking_id: uuid.UUID,
        new_status: BookingStatus,
        reason: str | None = None,
        changed_by_id: uuid.UUID | None = None,
    ) -> Booking:
        booking = self.booking_repo.get_for_update(booking_id)
        if booking is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booking not found.")
        enquiry = None
        previous_enquiry_status = None
        try:
            self.booking_repo.update_status(
                booking,
                new_status,
                reason=reason,
                changed_by_id=changed_by_id,
                commit=False,
            )
            if new_status == BookingStatus.COMPLETED and booking.enquiry_id is not None:
                enquiry = self.db.get(Enquiry, booking.enquiry_id)
                if enquiry is not None and enquiry.status != EnquiryStatus.CLOSED:
                    previous_enquiry_status = enquiry.status
                    enquiry.status = EnquiryStatus.CLOSED
            from app.services.tour_points_service import TourPointsService
            points_service = TourPointsService(self.db)
            points_service.award_booking_points(booking)
            points_service.reverse_booking_points(booking)
            self.db.commit()
            self.db.refresh(booking)
        except Exception:
            self.db.rollback()
            raise
        if enquiry is not None and previous_enquiry_status is not None:
            emit_enquiry_status_updated(
                enquiry,
                previous_status=previous_enquiry_status.value,
                new_status=EnquiryStatus.CLOSED.value,
            )
        return booking

    def delete_booking(self, booking_id: uuid.UUID) -> None:
        booking = self.booking_repo.get_for_update(booking_id)
        if booking is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booking not found.")
        self.booking_repo.delete(booking)

    def list_bookings_for_day(self, travel_day: date) -> list[Booking]:
        return self.booking_repo.list_for_day(travel_day)

    async def generate_booking_pdf(self, booking_id: uuid.UUID) -> dict:
        return await generate_and_upload_booking_pdf(self.get_booking(booking_id))

    def render_booking_pdf(self, booking_id: uuid.UUID) -> tuple[str, bytes]:
        booking = self.get_booking(booking_id)
        return booking.booking_code, build_booking_pdf(booking)

    def render_booking_invoice_pdf(self, booking_id: uuid.UUID) -> tuple[str, bytes]:
        booking = self.get_booking(booking_id)
        FinancialTransactionService(self.db).reconcile_booking_financials({booking.id}, commit=True)
        payments = PaymentService(self.db).get_all_booking_payments(booking_id)
        return booking.booking_code, build_booking_invoice_pdf(booking, payments)

    def render_booking_payment_receipt_pdf(
        self,
        booking_id: uuid.UUID,
        payment_id: uuid.UUID,
    ) -> tuple[str, bytes]:
        booking = self.get_booking(booking_id)
        FinancialTransactionService(self.db).reconcile_booking_financials({booking.id}, commit=True)
        payment = PaymentService(self.db).get_booking_payment(booking_id, payment_id)
        if payment.status != FinancialTransactionStatus.COMPLETED:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A receipt is available only for completed booking payments.",
            )
        receipt_name = f"{booking.booking_code}-payment-{payment.transaction_code}-receipt"
        return receipt_name, build_booking_payment_receipt_pdf(booking, payment)

    def render_booking_voucher_pdf(self, booking_id: uuid.UUID, voucher_type: str) -> tuple[str, bytes]:
        if voucher_type not in {"hotel", "vehicle"}:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Voucher type not found.")
        booking = self.get_booking(booking_id)
        has_voucher = (
            bool(booking.trip_items)
            and any(
                getattr(item, voucher_type, None) is not None
                for item in booking.trip_items
            )
        )
        if not has_voucher:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No {voucher_type} voucher details found for this booking.",
            )
        return booking.booking_code, build_booking_voucher_pdf(booking, voucher_type)

    async def email_booking(self, booking_id: uuid.UUID, recipient_email: str) -> None:
        booking = self.get_booking(booking_id)
        customer_name = booking.customer.name if booking.customer else "Customer"
        tour_name = booking.package.title if booking.package else "Travel booking"
        body, html_body = render_booking_email(
            customer_name,
            booking.booking_code,
            tour_name,
            booking.departure_date,
            booking.return_date,
        )
        def send() -> dict:
            return EmailService().send_email(
                str(recipient_email),
                f"Booking details {booking.booking_code} | Gantabyaa",
                body,
                attachments=[
                    (
                        f"{booking.booking_code}.pdf",
                        build_booking_pdf(booking),
                        "application/pdf",
                    )
                ],
                html_body=html_body,
            )

        await asyncio.to_thread(send)

    def add_traveller(
        self,
        booking_id: uuid.UUID,
        payload: BookingTravelerCreate,
        customer_id: uuid.UUID | None = None,
    ) -> dict:
        booking = self.get_booking(booking_id)
        self._ensure_booking_customer(booking, customer_id)
        booking = self.booking_repo.get_for_update(booking_id)
        if booking is None:
            raise HTTPException(status_code=404, detail="Booking not found.")
        ensure_unique_booking_travellers([payload.model_dump()], existing=booking.travellers)
        from app.models.booking_traveler import BookingTraveler
        try:
            self.booking_repo.adjust_departure_seats(booking, 1)
            traveler = BookingTraveler(booking=booking, **payload.model_dump())
            self.db.add(traveler)
            self.booking_repo.sync_primary_travellers(booking)
            self.db.commit()
            self.db.refresh(traveler)
            return traveler
        except Exception:
            self.db.rollback()
            raise

    def update_traveller(
        self,
        booking_id: uuid.UUID,
        traveller_id: uuid.UUID,
        payload: BookingTravelerUpdate,
        customer_id: uuid.UUID | None = None,
    ):
        booking = self.get_booking(booking_id)
        self._ensure_booking_customer(booking, customer_id)
        traveller = next((item for item in booking.travellers if item.id == traveller_id), None)
        if traveller is None:
            raise HTTPException(status_code=404, detail="Traveller not found.")
        return self.booking_repo.update_traveller(traveller, payload.model_dump(exclude_unset=True))

    def delete_traveller(
        self,
        booking_id: uuid.UUID,
        traveller_id: uuid.UUID,
        customer_id: uuid.UUID | None = None,
    ) -> None:
        booking = self.get_booking(booking_id)
        self._ensure_booking_customer(booking, customer_id)
        booking = self.booking_repo.get_for_update(booking_id)
        if booking is None:
            raise HTTPException(status_code=404, detail="Booking not found.")
        traveller = next((item for item in booking.travellers if item.id == traveller_id), None)
        if traveller is None:
            raise HTTPException(status_code=404, detail="Traveller not found.")
        try:
            self.booking_repo.adjust_departure_seats(booking, -1)
            self.booking_repo.delete_traveller(traveller, commit=False)
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    @staticmethod
    def _ensure_booking_customer(booking: Booking, customer_id: uuid.UUID | None) -> None:
        if customer_id is not None and booking.customer_id != customer_id:
            raise HTTPException(status_code=404, detail="Booking not found.")
