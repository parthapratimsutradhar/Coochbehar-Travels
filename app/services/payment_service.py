import uuid
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.enums import (
    FinancialTransactionCategory,
    FinancialTransactionStatus,
    FinancialTransactionType,
)
from app.models.account import Account
from app.models.audit_log import AuditLog
from app.repository.booking_repo import BookingRepository
from app.schemas.payment import BookingPaymentCreate
from app.models.financial_transaction import FinancialTransaction
from app.services.financial_service import FinancialService
from app.services.financial_transaction_service import FinancialTransactionService


class PaymentService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.booking_repo = BookingRepository(db)

    def record_payment(self, payload: BookingPaymentCreate, recorded_by: Account) -> FinancialTransaction:
        transaction_type = getattr(payload.transaction_type, "value", payload.transaction_type)
        if str(transaction_type).strip().upper() not in {"INCOME", "PAYMENT"}:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Only payment transactions can be recorded through this endpoint.",
            )
        booking = self.booking_repo.get_by_id(payload.booking_id)
        if not booking:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booking not found.")

        external_reference = f"booking-payment:{payload.transaction_id}" if payload.transaction_id else None
        if external_reference:
            existing = self.db.query(FinancialTransaction).filter(
                FinancialTransaction.external_reference == external_reference,
            ).one_or_none()
            if existing is not None:
                if existing.booking_id != booking.id:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="This payment transaction is already linked to another booking.",
                    )
                return existing
        self.db.commit()
        payment = FinancialService(self.db).record_booking_payment(
            booking_id=booking.id,
            customer_id=booking.customer_id,
            amount=payload.amount,
            currency=payload.currency,
            payment_method=payload.payment_method,
            payment_status=payload.status,
            gateway=payload.gateway,
            gateway_transaction_id=payload.transaction_id,
            external_reference=external_reference,
            description=payload.notes,
            recorded_by_account_id=recorded_by.id,
            transaction_date=payload.paid_at,
        )

        # Update booking paid and due amounts
        if payment.status == FinancialTransactionStatus.COMPLETED:
            FinancialTransactionService(self.db).reconcile_booking_financials({booking.id})
            from app.services.tour_points_service import TourPointsService
            TourPointsService(self.db).award_booking_points(booking)

        self.db.add(AuditLog(
            account_id=recorded_by.id,
            action="BOOKING_PAYMENT_CREATED",
            entity_type="FinancialTransaction",
            entity_id=payment.id,
            new_values={"amount": str(payment.amount), "booking_id": str(booking.id), "payment_method": str(payload.payment_method)},
        ))
        self.db.commit()

        return payment

    def list_booking_payments(
        self,
        booking_id: uuid.UUID,
        *,
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        if self.booking_repo.get_by_id(booking_id) is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booking not found.")

        query = self._booking_payments_query(booking_id)
        total_items = query.count()
        items = query.offset((page - 1) * page_size).limit(page_size).all()
        return {
            "items": items,
            "page": page,
            "page_size": page_size,
            "total_items": total_items,
            "total_pages": (total_items + page_size - 1) // page_size if total_items else 0,
        }

    def get_all_booking_payments(self, booking_id: uuid.UUID) -> list[FinancialTransaction]:
        if self.booking_repo.get_by_id(booking_id) is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booking not found.")
        return self._booking_payments_query(booking_id).all()

    def get_booking_payment(self, booking_id: uuid.UUID, payment_id: uuid.UUID) -> FinancialTransaction:
        payment = self._booking_payments_query(booking_id).filter(
            FinancialTransaction.id == payment_id,
        ).one_or_none()
        if payment is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booking payment not found.")
        return payment

    def _booking_payments_query(self, booking_id: uuid.UUID):
        return (
            self.db.query(FinancialTransaction)
            .filter(
                FinancialTransaction.booking_id == booking_id,
                FinancialTransaction.transaction_type == FinancialTransactionType.INCOME,
                FinancialTransaction.category == FinancialTransactionCategory.BOOKING_PAYMENT,
            )
            .order_by(FinancialTransaction.transaction_date.desc(), FinancialTransaction.created_at.desc())
        )
