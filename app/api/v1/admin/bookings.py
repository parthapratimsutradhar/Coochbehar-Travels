import uuid
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin_or_staff
from app.core.enums import BookingSource, BookingStatus
from app.db.database import get_db
from app.models.account import Account
from app.schemas.booking import (
    BookingDayDetailResponse,
    BookingDetailResponse,
    BookingEmailRequest,
    BookingResponse,
    BookingStatusUpdate,
    BookingTravelerCreate,
    BookingTravelerResponse,
    BookingTravelerUpdate,
    OfflineBookingCreate,
)
from app.schemas.pagination import PaginatedResponse, PaginationMeta
from app.schemas.payment import BookingPaymentCreate, BookingPaymentResponse, payment_response
from app.schemas.quotation import (
    QuotationHotelCreate,
    QuotationHotelResponse,
    QuotationVehicleCreate,
    QuotationVehicleResponse,
)
from app.schemas.response import ActionResponse, ErrorResponse, SuccessResponse
from app.services.booking_service import BookingService
from app.services.payment_service import PaymentService


router = APIRouter(prefix="/admin/bookings", tags=["Admin - Bookings"])


@router.post(
    "",
    response_model=SuccessResponse[BookingDetailResponse],
    status_code=status.HTTP_201_CREATED,
    responses={404: {"model": ErrorResponse}},
    summary="Create a booking with travellers and trip costs",
)
def create_booking(
    payload: OfflineBookingCreate,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=128),
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
) -> SuccessResponse[BookingDetailResponse]:
    service = BookingService(db)
    booking = service.create_offline_booking(payload, current_user, idempotency_key=idempotency_key)
    return SuccessResponse(
        message="Booking created successfully",
        data=service.get_booking_detail(booking.id),
    )


@router.get(
    "",
    response_model=PaginatedResponse[BookingResponse],
    summary="List all bookings",
)
def list_bookings(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    customer_id: uuid.UUID | None = Query(None),
    month: int | None = Query(None, ge=1, le=12),
    year: int | None = Query(None, ge=2000, le=2200),
    status_filter: BookingStatus | None = Query(None, alias="status"),
    source: BookingSource | None = Query(None),
    search: str | None = Query(None),
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
) -> PaginatedResponse[BookingResponse]:
    del current_user
    result = BookingService(db).list_all_bookings(
        page=page,
        page_size=page_size,
        customer_id=customer_id,
        month=month,
        year=year,
        status=status_filter,
        source=source,
        search=search,
    )
    return PaginatedResponse(
        message="Items fetched successfully",
        data=[BookingResponse.model_validate(item) for item in result["items"]],
        pagination=PaginationMeta(
            current_page=page,
            page_size=page_size,
            total_items=result["total_items"],
            total_pages=result["total_pages"],
            has_next=page < result["total_pages"],
            has_previous=page > 1,
        ),
    )


@router.get(
    "/day/{travel_day}",
    response_model=SuccessResponse[list[BookingDayDetailResponse]],
    summary="List bookings for a travel day",
)
def list_bookings_for_day(
    travel_day: date,
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
) -> SuccessResponse[list[BookingDayDetailResponse]]:
    del current_user
    bookings = BookingService(db).list_bookings_for_day(travel_day)
    return SuccessResponse(
        message="Bookings for the day fetched successfully",
        data=[BookingDayDetailResponse.model_validate(item) for item in bookings],
    )


@router.get(
    "/{booking_id}/pdf",
    responses={404: {"model": ErrorResponse}},
    summary="Download a booking PDF",
)
def download_booking_pdf(
    booking_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
) -> Response:
    del current_user
    booking_code, pdf_content = BookingService(db).render_booking_pdf(booking_id)
    return Response(
        content=pdf_content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{booking_code}.pdf"',
        },
    )


@router.get(
    "/{booking_id}/invoice.pdf",
    responses={404: {"model": ErrorResponse}},
    summary="Download a booking invoice with its payment history",
)
def download_booking_invoice(
    booking_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
) -> Response:
    del current_user
    booking_code, pdf_content = BookingService(db).render_booking_invoice_pdf(booking_id)
    return Response(
        content=pdf_content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{booking_code}-invoice.pdf"',
        },
    )


@router.get(
    "/{booking_id}/vouchers/{voucher_type}.pdf",
    responses={404: {"model": ErrorResponse}},
    summary="Download a hotel or vehicle voucher",
)
def download_booking_voucher_pdf(
    booking_id: uuid.UUID,
    voucher_type: Literal["hotel", "vehicle"],
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
) -> Response:
    del current_user
    booking_code, pdf_content = BookingService(db).render_booking_voucher_pdf(booking_id, voucher_type)
    return Response(
        content=pdf_content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{booking_code}-{voucher_type}-voucher.pdf"',
        },
    )


@router.post(
    "/{booking_id}/send",
    response_model=ActionResponse,
    summary="Email a booking PDF",
)
async def send_booking_pdf(
    booking_id: uuid.UUID,
    payload: BookingEmailRequest,
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
) -> ActionResponse:
    del current_user
    await BookingService(db).email_booking(booking_id, str(payload.recipient_email))
    return ActionResponse(message="Booking PDF sent successfully")


@router.get(
    "/{booking_id}",
    response_model=SuccessResponse[BookingDetailResponse],
    summary="Get booking details",
)
def get_booking(
    booking_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
) -> SuccessResponse[BookingDetailResponse]:
    del current_user
    return SuccessResponse(
        message="Booking details fetched successfully",
        data=BookingService(db).get_booking_detail(booking_id),
    )


@router.get(
    "/{booking_id}/payments",
    response_model=PaginatedResponse[BookingPaymentResponse],
    summary="List payments recorded against a booking",
)
def list_booking_payments(
    booking_id: uuid.UUID,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
) -> PaginatedResponse[BookingPaymentResponse]:
    del current_user
    result = PaymentService(db).list_booking_payments(
        booking_id,
        page=page,
        page_size=page_size,
    )
    return PaginatedResponse(
        message="Booking payments fetched successfully",
        data=[payment_response(item) for item in result["items"]],
        pagination=PaginationMeta(
            current_page=result["page"],
            page_size=result["page_size"],
            total_items=result["total_items"],
            total_pages=result["total_pages"],
            has_next=result["page"] < result["total_pages"],
            has_previous=result["page"] > 1,
        ),
    )


@router.get(
    "/{booking_id}/payments/{payment_id}/receipt.pdf",
    responses={404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}},
    summary="Download the receipt for one completed booking payment",
)
def download_booking_payment_receipt(
    booking_id: uuid.UUID,
    payment_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
) -> Response:
    del current_user
    receipt_name, pdf_content = BookingService(db).render_booking_payment_receipt_pdf(booking_id, payment_id)
    return Response(
        content=pdf_content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{receipt_name}.pdf"',
        },
    )


@router.post(
    "/{booking_id}/payments",
    response_model=SuccessResponse[BookingPaymentResponse],
    status_code=status.HTTP_201_CREATED,
    responses={404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}, 422: {"model": ErrorResponse}},
    summary="Record a payment against a booking",
)
def record_booking_payment(
    booking_id: uuid.UUID,
    payload: BookingPaymentCreate,
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
) -> SuccessResponse[BookingPaymentResponse]:
    if payload.booking_id is not None and payload.booking_id != booking_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="The payment booking_id must match the booking in the request path.",
        )
    payment = PaymentService(db).record_payment(
        payload.model_copy(update={"booking_id": booking_id}),
        current_user,
    )
    return SuccessResponse(
        message="Booking payment recorded successfully",
        data=payment_response(payment),
    )


@router.put(
    "/{booking_id}/trip-items/{trip_item_id}/hotel",
    response_model=SuccessResponse[QuotationHotelResponse],
    responses={400: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
    summary="Add or update hotel details for a booking trip item",
    description="Use trip_item_id='new' to create the first hotel trip item. Pass an existing UUID to update its details.",
)
def upsert_booking_hotel_details(
    booking_id: uuid.UUID,
    trip_item_id: uuid.UUID | Literal["new"],
    payload: QuotationHotelCreate,
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
) -> SuccessResponse[QuotationHotelResponse]:
    del current_user
    hotel = BookingService(db).upsert_booking_hotel_details(
        booking_id,
        None if trip_item_id == "new" else trip_item_id,
        payload,
    )
    return SuccessResponse(
        message="Booking hotel details saved successfully",
        data=QuotationHotelResponse.model_validate(hotel),
    )


@router.put(
    "/{booking_id}/trip-items/{trip_item_id}/vehicle",
    response_model=SuccessResponse[QuotationVehicleResponse],
    responses={400: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
    summary="Add or update vehicle details for a booking trip item",
    description="Use trip_item_id='new' to create the first transport trip item. Pass an existing UUID to update its details.",
)
def upsert_booking_vehicle_details(
    booking_id: uuid.UUID,
    trip_item_id: uuid.UUID | Literal["new"],
    payload: QuotationVehicleCreate,
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
) -> SuccessResponse[QuotationVehicleResponse]:
    del current_user
    vehicle = BookingService(db).upsert_booking_vehicle_details(
        booking_id,
        None if trip_item_id == "new" else trip_item_id,
        payload,
    )
    return SuccessResponse(
        message="Booking vehicle details saved successfully",
        data=QuotationVehicleResponse.model_validate(vehicle),
    )


@router.patch(
    "/{booking_id}/status",
    response_model=ActionResponse,
    summary="Update booking status",
)
def update_booking_status(
    booking_id: uuid.UUID,
    payload: BookingStatusUpdate,
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
) -> ActionResponse:
    BookingService(db).update_booking_status(
        booking_id,
        payload.status,
        payload.reason,
        changed_by_id=current_user.id,
    )
    return ActionResponse(message="Booking status updated successfully")


@router.delete(
    "/{booking_id}",
    response_model=ActionResponse,
    summary="Delete a booking",
)
def delete_booking(
    booking_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
) -> ActionResponse:
    del current_user
    BookingService(db).delete_booking(booking_id)
    return ActionResponse(message="Booking deleted successfully")


@router.post(
    "/{booking_id}/travellers",
    response_model=SuccessResponse[BookingTravelerResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Add a traveller to a booking",
)
def add_traveller(
    booking_id: uuid.UUID,
    payload: BookingTravelerCreate,
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
) -> SuccessResponse[BookingTravelerResponse]:
    del current_user
    traveller = BookingService(db).add_traveller(booking_id, payload)
    return SuccessResponse(message="Traveller added successfully", data=traveller)


@router.patch(
    "/{booking_id}/travellers/{traveller_id}",
    response_model=ActionResponse,
    summary="Update booking traveller",
)
def update_traveller(
    booking_id: uuid.UUID,
    traveller_id: uuid.UUID,
    payload: BookingTravelerUpdate,
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
) -> ActionResponse:
    del current_user
    BookingService(db).update_traveller(booking_id, traveller_id, payload)
    return ActionResponse(message="Traveller updated successfully")


@router.delete(
    "/{booking_id}/travellers/{traveller_id}",
    response_model=ActionResponse,
    summary="Delete booking traveller",
)
def delete_traveller(
    booking_id: uuid.UUID,
    traveller_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
) -> ActionResponse:
    del current_user
    BookingService(db).delete_traveller(booking_id, traveller_id)
    return ActionResponse(message="Traveller deleted successfully")
