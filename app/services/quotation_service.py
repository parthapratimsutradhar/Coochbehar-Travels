from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import uuid
from typing import TYPE_CHECKING
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.enums import BookingSource, BookingStatus, CostItemType, EnquiryStatus, QuotationStatus, TourType
from app.models.account import Account
from app.models.destination import Destination
from app.models.enquiry import Enquiry
from app.models.quotation import Quotation
from app.models.tour_package import TourPackage
from app.models.tour_variant import TourVariant
from app.repository.tour_departure_repo import TourDepartureRepository
from app.repository.enquiry_repo import EnquiryRepository
from app.repository.quotation_repo import QuotationRepository
from app.schemas.quotation import (
    QuotationCreate,
    QuotationResponse,
    QuotationUpdate,
    QuotationVersionCreate,
)
from app.email.service import EmailService
from app.email.templates.quotation import render_quotation_email
from app.services.quotation_pdf_service import build_quotation_pdf
from app.services.socket_service import emit_enquiry_status_updated

REISSUABLE_QUOTATION_STATUSES = {
    QuotationStatus.REJECTED,
    QuotationStatus.EXPIRED,
    QuotationStatus.CANCELLED,
}


if TYPE_CHECKING:
    from app.models.booking import Booking


class QuotationService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.quotation_repo = QuotationRepository(db)
        self.enquiry_repo = EnquiryRepository(db)

    @staticmethod
    def _validate_trip_detail_counts(
        item_types: list[CostItemType],
        hotel_count: int,
        vehicle_count: int,
    ) -> None:
        hotel_item_count = sum(item_type == CostItemType.HOTEL for item_type in item_types)
        vehicle_item_count = sum(
            item_type in {CostItemType.TRANSPORT, CostItemType.TRANSFER}
            for item_type in item_types
        )
        if hotel_count > hotel_item_count:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Hotel details can only be supplied for hotel quotation items.",
            )
        if vehicle_count > vehicle_item_count:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Vehicle details can only be supplied for transport or transfer quotation items.",
            )

    def create_quotation(self, payload: QuotationCreate, staff_user: Account) -> Quotation:
        enquiry = self.enquiry_repo.get_by_id(payload.enquiry_id)
        if not enquiry:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Enquiry not found.")

        latest_quotation = self.quotation_repo.get_latest_for_enquiry(payload.enquiry_id)
        if latest_quotation and latest_quotation.status not in REISSUABLE_QUOTATION_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A new quotation can only be created after the latest quotation is rejected, expired, or cancelled.",
            )

        hotels = payload.hotels or []
        vehicles = payload.vehicles or []
        self._validate_trip_detail_counts(
            [item.item_type for item in payload.items],
            len(hotels),
            len(vehicles),
        )

        version = (latest_quotation.version if latest_quotation else 0) + 1
        quotation_code = f"QT-{enquiry.enquiry_code}-V{version}"

        # Calculate totals from items if provided
        items_data = [item.model_dump() for item in payload.items]
        for item in items_data:
            item["total_price"] = item["unit_price"] * item["quantity"]
        subtotal = payload.subtotal
        if items_data and subtotal == Decimal(0):
            subtotal = sum((it["unit_price"] * it["quantity"] for it in items_data), Decimal(0))
        total_amount = max(Decimal(0), subtotal - payload.discount_amount + payload.tax_amount)

        quotation_data = {
            "quotation_code": quotation_code,
            "version": version,
            "customer_id": enquiry.customer_id,
            "enquiry_id": payload.enquiry_id,
            "package_id": payload.package_id,
            "variant_id": payload.variant_id,
            "departure_id": payload.departure_id,
            "destination_id": payload.destination_id,
            "tour_name": payload.tour_name or "Untitled quotation",
            "travel_date": payload.travel_date,
            "return_date": payload.return_date,
            "subtotal": subtotal,
            "discount_amount": payload.discount_amount,
            "tax_amount": payload.tax_amount,
            "total_amount": total_amount,
            "valid_until": payload.valid_until,
            "status": QuotationStatus.DRAFT,
            "terms_and_conditions": payload.terms_and_conditions,
            "important_notes": payload.important_notes,
            "inclusion": payload.inclusion,
            "exclusion": payload.exclusion,
            "created_by_account_id": staff_user.id,
        }

        quotation = self.quotation_repo.create(
            quotation_data,
            items=items_data,
            hotels=[hotel.model_dump() for hotel in hotels],
            vehicles=[vehicle.model_dump() for vehicle in vehicles],
            itinerary=[item.model_dump() for item in payload.itinerary],
        )

        return quotation

    def get_quotation(self, quotation_id: uuid.UUID) -> Quotation:
        q = self.quotation_repo.get_by_id(quotation_id)
        if not q:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Quotation not found.")
        return q

    def get_quotation_by_code(self, quotation_code: str) -> Quotation:
        quotation = self.quotation_repo.get_by_code(quotation_code)
        if not quotation:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Quotation not found.")
        return quotation

    def get_quotation_by_reference(self, quotation_reference: str) -> Quotation:
        quotation = self.quotation_repo.get_by_code(quotation_reference)
        if quotation is None:
            try:
                quotation_id = uuid.UUID(quotation_reference)
            except ValueError:
                quotation_id = None
            if quotation_id is not None:
                quotation = self.quotation_repo.get_by_id(quotation_id)
        if not quotation:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Quotation not found.")
        return quotation

    def list_all_quotations(
        self,
        page: int = 1,
        page_size: int = 20,
        status: QuotationStatus | None = None,
        search: str | None = None,
        enquiry_id: uuid.UUID | None = None,
    ) -> dict:
        items, total = self.quotation_repo.list_all(
            page=page,
            page_size=page_size,
            status=status,
            search=search,
            enquiry_id=enquiry_id,
        )
        total_pages = (total + page_size - 1) // page_size if total else 0
        return {
            "items": items,
            "page": page,
            "page_size": page_size,
            "total_items": total,
            "total_pages": total_pages,
        }

    def list_enquiry_quotations(self, enquiry_id: uuid.UUID) -> list[Quotation]:
        quotations = self.quotation_repo.list_for_enquiry(enquiry_id)
        self._apply_customer_view_status(quotations)
        return quotations

    def mark_quotation_viewed(self, quotation: Quotation) -> Quotation:
        self._apply_customer_view_status([quotation])
        return quotation

    def customer_quotation_response_data(self, quotation: Quotation) -> dict:
        variant = self.db.get(TourVariant, quotation.variant_id) if quotation.variant_id else None
        package = self.db.get(TourPackage, quotation.package_id) if quotation.package_id else None
        if package is None and variant is not None:
            package = self.db.get(TourPackage, variant.package_id)
        destination = self.db.get(Destination, quotation.destination_id) if quotation.destination_id else None
        if destination is None and package is not None and package.destination_id is not None:
            destination = self.db.get(Destination, package.destination_id)

        items = list(quotation.items or [])
        nested_fields = {
            "customer",
            "package",
            "variant",
            "destination",
            "created_by",
            "items",
            "hotels",
            "vehicles",
            "itinerary",
        }
        data = {
            field: getattr(quotation, field, None)
            for field in QuotationResponse.model_fields
            if field not in nested_fields
        }
        data.update(
            customer=quotation.customer,
            package={"name": package.title} if package is not None else None,
            variant={"name": variant.name} if variant is not None else None,
            destination={"name": destination.name} if destination is not None else None,
            created_by=getattr(quotation, "created_by", None),
            items=[
                item
                for item in items
                if getattr(item, "hotel", None) is None
                and getattr(item, "vehicle", None) is None
            ],
            hotels=[item.hotel for item in items if getattr(item, "hotel", None) is not None],
            vehicles=[item.vehicle for item in items if getattr(item, "vehicle", None) is not None],
            itinerary=list(quotation.itinerary or []),
        )
        return data

    def _apply_customer_view_status(self, quotations: list[Quotation]) -> None:
        now = datetime.now(timezone.utc)
        changed_quotations = []
        for quotation in quotations:
            if (
                quotation.status in {QuotationStatus.SENT, QuotationStatus.VIEWED}
                and self._is_past_validity(quotation, now)
            ):
                quotation.status = QuotationStatus.EXPIRED
                changed_quotations.append(quotation)
            elif quotation.status == QuotationStatus.SENT:
                quotation.status = QuotationStatus.VIEWED
                changed_quotations.append(quotation)
        if changed_quotations:
            self.db.commit()
            for quotation in changed_quotations:
                self.db.refresh(quotation)

    def list_customer_quotations(self, customer_id: uuid.UUID, skip: int = 0, limit: int = 50) -> list[Quotation]:
        return self.quotation_repo.list_for_customer(customer_id, skip=skip, limit=limit)

    def create_quotation_version(
        self,
        quotation_id: uuid.UUID,
        payload: QuotationVersionCreate,
        staff_user: Account,
    ) -> Quotation:
        previous = self.get_quotation(quotation_id)
        latest_quotation = self.quotation_repo.get_latest_for_enquiry(previous.enquiry_id)
        if (
            previous.status not in REISSUABLE_QUOTATION_STATUSES
            or latest_quotation is None
            or latest_quotation.id != previous.id
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Only the latest rejected, expired, or cancelled quotation can be revised into a new version.",
            )
        if not previous.enquiry:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Quotation is not linked to an enquiry.",
            )

        values = payload.model_dump(exclude_unset=True)
        items_data = values.pop("items", None)
        hotels_data = values.pop("hotels", None)
        vehicles_data = values.pop("vehicles", None)
        itinerary_data = values.pop("itinerary", None)

        if items_data is None:
            items_data = [
                {
                    "item_type": item.item_type,
                    "name": item.name,
                    "description": item.description,
                    "quantity": item.quantity,
                    "unit_price": item.unit_price,
                    "total_price": item.total_price,
                }
                for item in previous.items
            ]
        else:
            for item in items_data:
                item["total_price"] = item["unit_price"] * item["quantity"]

        if hotels_data is None:
            hotels_data = [
                {
                    "hotel_id": item.hotel.hotel_id,
                    "hotel_name": item.hotel.hotel_name,
                    "check_in": item.hotel.check_in,
                    "check_out": item.hotel.check_out,
                    "nights": item.hotel.nights,
                    "room_count": item.hotel.room_count,
                    "room_type": item.hotel.room_type,
                    "place": item.hotel.place,
                    "address": item.hotel.address,
                    "contact_person": item.hotel.contact_person,
                    "contact_number": item.hotel.contact_number,
                    "paid_by_traveller": item.hotel.paid_by_traveller,
                }
                for item in previous.items
                if item.hotel
            ]
        if vehicles_data is None:
            vehicles_data = [
                {
                    "vehicle_id": item.vehicle.vehicle_id,
                    "vehicle_name": item.vehicle.vehicle_name,
                    "vehicle_type": item.vehicle.vehicle_type,
                    "start_date": item.vehicle.start_date,
                    "end_date": item.vehicle.end_date,
                    "rental_minutes": item.vehicle.rental_minutes,
                    "quantity": item.vehicle.quantity,
                    "pickup_location": item.vehicle.pickup_location,
                    "drop_location": item.vehicle.drop_location,
                    "owner_name": item.vehicle.owner_name,
                    "owner_contact": item.vehicle.owner_contact,
                    "driver_name": item.vehicle.driver_name,
                    "driver_contact": item.vehicle.driver_contact,
                    "registration_number": item.vehicle.registration_number,
                    "paid_by_traveller": item.vehicle.paid_by_traveller,
                }
                for item in previous.items
                if item.vehicle
            ]

        if itinerary_data is None:
            itinerary_data = [
                {
                    "day_number": day.day_number,
                    "date": day.date,
                    "title": day.title,
                    "description": day.description,
                    "overnight_location": day.overnight_location,
                    "meal_plan": day.meal_plan,
                    "sort_order": day.sort_order,
                }
                for day in previous.itinerary
            ]

        self._validate_trip_detail_counts(
            [item["item_type"] for item in items_data],
            len(hotels_data),
            len(vehicles_data),
        )

        if "subtotal" not in values and items_data:
            values["subtotal"] = sum(
                (item["unit_price"] * item["quantity"] for item in items_data),
                Decimal(0),
            )
        subtotal = values.get("subtotal", previous.subtotal)
        discount = values.get("discount_amount", previous.discount_amount)
        tax = values.get("tax_amount", previous.tax_amount)
        values["total_amount"] = max(Decimal(0), subtotal - discount + tax)

        version = self.quotation_repo.get_latest_version(previous.enquiry_id) + 1
        quotation_data = {
            "quotation_code": f"QT-{previous.enquiry.enquiry_code}-V{version}",
            "version": version,
            "customer_id": previous.customer_id,
            "enquiry_id": previous.enquiry_id,
            "package_id": values.pop("package_id", previous.package_id),
            "variant_id": values.pop("variant_id", previous.variant_id),
            "departure_id": values.pop("departure_id", previous.departure_id),
            "destination_id": values.pop("destination_id", previous.destination_id),
            "tour_name": values.pop("tour_name", previous.tour_name),
            "travel_date": values.pop("travel_date", previous.travel_date),
            "return_date": values.pop("return_date", previous.return_date),
            "subtotal": subtotal,
            "discount_amount": discount,
            "tax_amount": tax,
            "total_amount": values.pop("total_amount"),
            "valid_until": values.pop("valid_until", previous.valid_until),
            "status": QuotationStatus.DRAFT,
            "terms_and_conditions": values.pop("terms_and_conditions", previous.terms_and_conditions),
            "important_notes": values.pop("important_notes", previous.important_notes),
            "inclusion": values.pop("inclusion", previous.inclusion),
            "exclusion": values.pop("exclusion", previous.exclusion),
            "created_by_account_id": staff_user.id,
        }
        return self.quotation_repo.create(
            quotation_data,
            items=items_data,
            hotels=hotels_data,
            vehicles=vehicles_data,
            itinerary=itinerary_data,
        )

    def update_quotation(
        self,
        quotation_id: uuid.UUID,
        payload: QuotationUpdate,
        staff_user: Account,
    ) -> Quotation:
        quotation = self.get_quotation(quotation_id)
        if quotation.status not in {QuotationStatus.DRAFT, QuotationStatus.REJECTED}:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Quotation can only be updated before it is sent to the customer.",
            )

        values = payload.model_dump(exclude_unset=True)
        items = values.pop("items", None)
        hotels = values.pop("hotels", None)
        vehicles = values.pop("vehicles", None)
        itinerary = values.pop("itinerary", None)
        item_types = (
            [item.item_type for item in payload.items]
            if items is not None
            else [item.item_type for item in quotation.items]
        )
        self._validate_trip_detail_counts(
            item_types,
            len(hotels) if hotels is not None else 0,
            len(vehicles) if vehicles is not None else 0,
        )

        if items is not None:
            for item in items:
                item["total_price"] = item.get("unit_price", Decimal(0)) * item.get("quantity", 1)
            subtotal = values.get("subtotal")
            if subtotal is None:
                subtotal = sum((Decimal(str(item["unit_price"])) * item["quantity"] for item in items), Decimal(0))
            values["subtotal"] = subtotal
            current_discount = values.get("discount_amount", quotation.discount_amount)
            current_tax = values.get("tax_amount", quotation.tax_amount)
            values["total_amount"] = max(Decimal(0), Decimal(str(subtotal)) - Decimal(str(current_discount)) + Decimal(str(current_tax)))

        if values.get("subtotal") is not None and "total_amount" not in values:
            subtotal = Decimal(str(values["subtotal"]))
            discount = Decimal(str(values.get("discount_amount", quotation.discount_amount)))
            tax = Decimal(str(values.get("tax_amount", quotation.tax_amount)))
            values["total_amount"] = max(Decimal(0), subtotal - discount + tax)

        self.quotation_repo.update(
            quotation,
            values,
            items=[dict(item) for item in items] if items is not None else None,
            hotels=[dict(hotel) for hotel in hotels] if hotels is not None else None,
            vehicles=[dict(vehicle) for vehicle in vehicles] if vehicles is not None else None,
            itinerary=[dict(day) for day in itinerary] if itinerary is not None else None,
        )
        return self.get_quotation(quotation_id)

    @staticmethod
    def _validate_admin_status_change(
        quotation: Quotation,
        new_status: QuotationStatus,
    ) -> None:
        allowed_transitions = {
            (QuotationStatus.DRAFT, QuotationStatus.SENT),
            (QuotationStatus.SENT, QuotationStatus.CANCELLED),
        }
        if (quotation.status, new_status) not in allowed_transitions:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Admins can only send draft quotations or cancel sent quotations.",
            )

    def update_quotation_status(self, quotation_id: uuid.UUID, status: QuotationStatus) -> Quotation:
        quotation = self.get_quotation(quotation_id)
        self._validate_admin_status_change(quotation, status)
        enquiry = None
        previous_enquiry_status = None
        if status == QuotationStatus.SENT:
            quotation.sent_at = datetime.now(timezone.utc)
            enquiry = self.db.get(Enquiry, quotation.enquiry_id)
            if (
                enquiry is not None
                and enquiry.status not in {
                    EnquiryStatus.CONVERTED,
                    EnquiryStatus.CANCELLED,
                    EnquiryStatus.CLOSED,
                }
            ):
                previous_enquiry_status = enquiry.status
                enquiry.status = EnquiryStatus.QUOTED

        updated = self.quotation_repo.update_status(quotation, status)
        if enquiry is not None and previous_enquiry_status is not None:
            emit_enquiry_status_updated(
                enquiry,
                previous_status=previous_enquiry_status.value,
                new_status=EnquiryStatus.QUOTED.value,
            )
        return updated

    @staticmethod
    def _is_past_validity(quotation: Quotation, now: datetime) -> bool:
        if quotation.valid_until is None:
            return False
        valid_until = quotation.valid_until
        if valid_until.tzinfo is None:
            valid_until = valid_until.replace(tzinfo=timezone.utc)
        else:
            valid_until = valid_until.astimezone(timezone.utc)
        return valid_until <= now

    def expire_due_quotations(self, now: datetime | None = None) -> int:
        current_time = now or datetime.now(timezone.utc)
        if current_time.tzinfo is None:
            current_time = current_time.replace(tzinfo=timezone.utc)
        else:
            current_time = current_time.astimezone(timezone.utc)

        expired_count = 0
        for quotation in self.quotation_repo.list_expirable():
            if self._is_past_validity(quotation, current_time):
                quotation.status = QuotationStatus.EXPIRED
                expired_count += 1
        if expired_count:
            self.db.commit()
        return expired_count

    def delete_quotation(self, quotation_id: uuid.UUID) -> None:
        self.quotation_repo.delete(self.get_quotation(quotation_id))

    def generate_quotation_pdf(self, quotation_id: uuid.UUID) -> tuple[str, bytes]:
        quotation = self.get_quotation(quotation_id)
        return quotation.quotation_code, build_quotation_pdf(quotation)

    async def email_quotation(self, quotation_id: uuid.UUID, recipient_email: str) -> None:
        quotation = self.get_quotation(quotation_id)
        self._validate_admin_status_change(quotation, QuotationStatus.SENT)
        customer_name = quotation.customer.name if quotation.customer else "Customer"
        body, html_body = render_quotation_email(
            customer_name,
            quotation.quotation_code,
            quotation.tour_name,
            quotation.travel_date,
            quotation.return_date,
            quotation.valid_until,
        )
        EmailService().send_email(
            recipient_email,
            f"Your trip quotation {quotation.quotation_code} | Gantabyaa",
            body,
            attachments=[
                (
                    f"{quotation.quotation_code}.pdf",
                    build_quotation_pdf(quotation),
                    "application/pdf",
                )
            ],
            html_body=html_body,
        )

    def send_quotation(self, quotation_id: uuid.UUID) -> Quotation:
        quotation = self.get_quotation(quotation_id)
        quotation.sent_at = datetime.now(timezone.utc)
        return self.quotation_repo.update_status(quotation, QuotationStatus.SENT)

    def _create_booking_from_quotation(
        self,
        quotation: Quotation,
        booking_fields: dict,
        travellers: list[dict] | None = None,
    ) -> Booking:
        from app.repository.booking_repo import BookingRepository

        booking_data = {
            "booking_code": f"BK-{uuid.uuid4().hex[:8].upper()}",
            "customer_id": quotation.customer_id,
            "enquiry_id": quotation.enquiry_id,
            "package_id": quotation.package_id,
            "variant_id": quotation.variant_id,
            "departure_id": self._resolve_quotation_departure_id(
                quotation,
                booking_fields,
                travellers,
            ),
            "quotation_id": quotation.id,
            "subtotal": quotation.subtotal,
            "discount_amount": quotation.discount_amount,
            "total_amount": quotation.total_amount,
            "paid_amount": Decimal(0),
            "due_amount": quotation.total_amount,
        }
        booking_data.update(booking_fields)
        quotation_items = list(quotation.items or [])
        items = [
            {
                field: getattr(item, field)
                for field in ("item_type", "name", "description", "quantity", "unit_price", "total_price")
            }
            for item in quotation_items
        ]
        hotels = [
            {
                field: getattr(item.hotel, field)
                for field in (
                    "hotel_id",
                    "hotel_name",
                    "check_in",
                    "check_out",
                    "nights",
                    "room_count",
                    "room_type",
                    "place",
                    "address",
                    "contact_person",
                    "contact_number",
                    "paid_by_traveller",
                )
            }
            for item in quotation_items
            if item.hotel is not None
        ]
        vehicles = [
            {
                field: getattr(item.vehicle, field)
                for field in (
                    "vehicle_id",
                    "vehicle_name",
                    "vehicle_type",
                    "start_date",
                    "end_date",
                    "rental_minutes",
                    "quantity",
                    "pickup_location",
                    "drop_location",
                    "owner_name",
                    "owner_contact",
                    "driver_name",
                    "driver_contact",
                    "registration_number",
                    "paid_by_traveller",
                )
            }
            for item in quotation_items
            if item.vehicle is not None
        ]
        itinerary = [
            {
                field: getattr(day, field)
                for field in ("day_number", "date", "title", "description", "overnight_location", "meal_plan", "sort_order")
            }
            for day in quotation.itinerary or []
        ]
        enquiry = (
            self.db.get(Enquiry, quotation.enquiry_id)
            if quotation.enquiry_id and hasattr(self.db, "get")
            else None
        )
        previous_enquiry_status = enquiry.status if enquiry else None
        if booking_data.get("status", BookingStatus.CONFIRMED) == BookingStatus.CONFIRMED:
            quotation.status = QuotationStatus.ACCEPTED
            quotation.accepted_at = getattr(quotation, "accepted_at", None) or datetime.now(timezone.utc)
        if enquiry is not None:
            enquiry.status = EnquiryStatus.CONVERTED

        try:
            booking = BookingRepository(self.db).create(
                booking_data,
                travellers=travellers,
                items=items,
                hotels=hotels,
                vehicles=vehicles,
                itinerary=itinerary,
                commit=False,
            )
            from app.services.tour_points_service import TourPointsService
            TourPointsService(self.db).award_booking_points(booking)
            self.db.commit()
            self.db.refresh(booking)
        except Exception:
            self.db.rollback()
            raise

        if (
            enquiry is not None
            and previous_enquiry_status != EnquiryStatus.CONVERTED
        ):
            emit_enquiry_status_updated(
                enquiry,
                previous_status=previous_enquiry_status.value,
                new_status=EnquiryStatus.CONVERTED.value,
            )
        return booking

    def _resolve_quotation_departure_id(
        self,
        quotation: Quotation,
        booking_fields: dict,
        travellers: list[dict] | None,
    ) -> uuid.UUID | None:
        if quotation.departure_id is not None:
            return quotation.departure_id

        enquiry = quotation.enquiry
        variant_id = quotation.variant_id or (enquiry.variant_id if enquiry else None)
        travel_date = quotation.travel_date.date() if quotation.travel_date else (
            enquiry.travel_date if enquiry else None
        )
        if variant_id is None or travel_date is None:
            return None

        departures = TourDepartureRepository(self.db).list_by_variant_and_date(variant_id, travel_date)
        if len(departures) == 1:
            return departures[0].id
        if not departures:
            return None

        seat_count = len(travellers) if travellers else sum(
            booking_fields.get(field, 0) or 0
            for field in ("adult_count", "child_count", "senior_count")
        )
        available = [departure for departure in departures if departure.available_seats >= seat_count]
        if len(available) == 1:
            return available[0].id
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Select a specific departure for this quotation before accepting it.",
        )

    def accept_quotation(
        self,
        quotation_id: uuid.UUID,
        customer: Account,
        travellers: list[dict],
    ) -> Booking:
        quotation = self.get_quotation(quotation_id)
        if quotation.customer_id != customer.id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You can only accept your own quotation.")

        self.expire_due_quotations()
        self.db.refresh(quotation)
        if quotation.status not in {QuotationStatus.SENT, QuotationStatus.VIEWED}:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Only a sent quotation can be accepted.",
            )

        quotation.accepted_at = datetime.now(timezone.utc)
        quotation.status = QuotationStatus.ACCEPTED

        enquiry = quotation.enquiry
        package = self.db.get(TourPackage, quotation.package_id) if quotation.package_id else None
        if package is None and quotation.variant_id:
            variant = self.db.get(TourVariant, quotation.variant_id)
            package = self.db.get(TourPackage, variant.package_id) if variant else None
        destination = self.db.get(Destination, quotation.destination_id) if quotation.destination_id else None
        booking_type = (
            package.type
            if package
            else TourType.DOMESTIC if destination is None or destination.is_domestic else TourType.INTERNATIONAL
        )
        booking_fields = {
            "booking_type": booking_type,
            "source": BookingSource.WEBSITE,
            "status": BookingStatus.CONFIRMED,
            "departure_date": quotation.travel_date.date() if quotation.travel_date else None,
            "return_date": quotation.return_date.date() if quotation.return_date else None,
            "adult_count": (enquiry.adult_count if enquiry and enquiry.adult_count else len(travellers)),
            "child_count": enquiry.child_count if enquiry and enquiry.child_count else 0,
            "senior_count": enquiry.senior_count if enquiry and enquiry.senior_count else 0,
            "notes": None,
            "created_by": customer.id,
        }
        try:
            booking_fields["departure_id"] = self._resolve_quotation_departure_id(
                quotation,
                booking_fields,
                travellers,
            )
            return self._create_booking_from_quotation(
                quotation,
                booking_fields,
                travellers=travellers,
            )
        except Exception:
            self.db.rollback()
            raise

    def reject_quotation(
        self,
        quotation_id: uuid.UUID,
        customer: Account,
        reason: str,
    ) -> Quotation:
        quotation = self.get_quotation(quotation_id)
        if quotation.customer_id != customer.id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You can only reject your own quotation.")

        self.expire_due_quotations()
        self.db.refresh(quotation)
        if quotation.status not in {QuotationStatus.SENT, QuotationStatus.VIEWED}:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This quotation can no longer be rejected.",
            )

        quotation.rejected_at = datetime.now(timezone.utc)
        quotation.rejected_reason = reason.strip()
        return self.quotation_repo.update_status(quotation, QuotationStatus.REJECTED)

    def convert_quotation_to_booking(
        self,
        quotation_id: uuid.UUID,
        staff_user: Account,
        booking_type: str = "PACKAGE",
        notes: str | None = None,
    ) -> Booking:
        quotation = self.get_quotation(quotation_id)

        if not quotation.customer_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Quotation must be linked to a customer account before converting to a booking.",
            )

        package = self.db.get(TourPackage, quotation.package_id) if quotation.package_id else None
        if package is None and quotation.variant_id:
            variant = self.db.get(TourVariant, quotation.variant_id)
            package = self.db.get(TourPackage, variant.package_id) if variant else None
        destination = self.db.get(Destination, quotation.destination_id) if quotation.destination_id else None
        resolved_booking_type = (
            package.type
            if package
            else TourType.DOMESTIC
            if destination is None or destination.is_domestic
            else TourType.INTERNATIONAL
        )

        return self._create_booking_from_quotation(
            quotation,
            {
                "booking_type": resolved_booking_type,
                "source": BookingSource.OFFLINE,
                "sales_account_id": staff_user.id,
                "status": BookingStatus.CONFIRMED,
                "adult_count": quotation.enquiry.adult_count or 1,
                "child_count": quotation.enquiry.child_count or 0,
                "senior_count": quotation.enquiry.senior_count or 0,
                "notes": notes,
                "created_by": staff_user.id,
            },
        )
