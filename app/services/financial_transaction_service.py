import csv
import io
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Iterable

from fastapi import HTTPException, status
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, TableStyle
from sqlalchemy import case, func, or_
from sqlalchemy.orm import Session, joinedload

from app.core.enums import (
    AccountRole,
    BookingStatus,
    FinancialExpenseApprovalStatus,
    FinancialExpenseType,
    FinancialTransactionCategory,
    FinancialTransactionStatus,
    FinancialTransactionType,
    PaymentMethod,
)
from app.models.account import Account
from app.models.booking import Booking
from app.models.financial_transaction import FinancialTransaction
from app.models.hotel import Hotel
from app.models.vehicle import Vehicle
from app.models.vendor import Vendor
from app.services.financial_voucher_pdf_service import build_financial_voucher_pdf
from app.services.pdf_theme import full_width_table
from app.services.vendor_payment_reporting import net_vendor_payment_expenses


class FinancialTransactionService:
    def __init__(self, db: Session) -> None:
        self.db = db

    @staticmethod
    def _booking_payment_amount(transaction: FinancialTransaction) -> Decimal:
        if (
            transaction.booking_id is not None
            and transaction.transaction_type == FinancialTransactionType.INCOME
            and transaction.category == FinancialTransactionCategory.BOOKING_PAYMENT
            and transaction.status == FinancialTransactionStatus.COMPLETED
        ):
            return Decimal(transaction.amount)
        return Decimal("0")

    def reconcile_booking_financials(
        self,
        booking_ids: Iterable[uuid.UUID],
        *,
        commit: bool = False,
    ) -> None:
        payment_statuses = {
            BookingStatus.CONFIRMED,
            BookingStatus.PARTIALLY_PAID,
            BookingStatus.FULLY_PAID,
        }
        for booking_id in set(booking_ids):
            booking = self.db.query(Booking).filter(Booking.id == booking_id).with_for_update().one_or_none()
            if booking is None:
                continue

            payment_count, completed_payment_total = self.db.query(
                func.count(FinancialTransaction.id),
                func.coalesce(
                    func.sum(
                        case(
                            (
                                FinancialTransaction.status == FinancialTransactionStatus.COMPLETED,
                                FinancialTransaction.amount,
                            ),
                            else_=Decimal("0"),
                        )
                    ),
                    Decimal("0"),
                ),
            ).filter(
                FinancialTransaction.booking_id == booking_id,
                FinancialTransaction.transaction_type == FinancialTransactionType.INCOME,
                FinancialTransaction.category == FinancialTransactionCategory.BOOKING_PAYMENT,
            ).one()
            if payment_count:
                booking.paid_amount = max(Decimal("0"), Decimal(str(completed_payment_total or 0)))
            else:
                booking.paid_amount = max(Decimal("0"), Decimal(str(booking.paid_amount or 0)))
            booking.due_amount = max(Decimal("0"), booking.total_amount - booking.paid_amount)
            if booking.status in payment_statuses:
                if booking.paid_amount == 0:
                    booking.status = BookingStatus.CONFIRMED
                elif booking.due_amount == 0:
                    booking.status = BookingStatus.FULLY_PAID
                else:
                    booking.status = BookingStatus.PARTIALLY_PAID
        if commit:
            self.db.commit()

    @staticmethod
    def normalize_transaction_type(value: str | None) -> FinancialTransactionType:
        mapping = {
            "INCOME": FinancialTransactionType.INCOME,
            "EXPENSE": FinancialTransactionType.EXPENSE,
            "BOOKING_PAYMENT": FinancialTransactionType.INCOME,
            "BOOKING_INCOME": FinancialTransactionType.INCOME,
            "BOOKING_REFUND": FinancialTransactionType.EXPENSE,
            "WALLET_CREDIT": FinancialTransactionType.INCOME,
            "WALLET_DEBIT": FinancialTransactionType.EXPENSE,
            "VENDOR_PAYMENT": FinancialTransactionType.EXPENSE,
            "TRANSFER": FinancialTransactionType.INCOME,
            "ADJUSTMENT": FinancialTransactionType.EXPENSE,
            "REFERRAL_INCOME": FinancialTransactionType.INCOME,
            "REFERRAL_REWARD": FinancialTransactionType.INCOME,
        }
        normalized = (value or "EXPENSE").strip().upper()
        if normalized in mapping:
            return mapping[normalized]
        try:
            return FinancialTransactionType(normalized)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Unsupported transaction type: {value}",
            ) from exc

    @staticmethod
    def normalize_category(
        value: str | FinancialTransactionCategory | None,
    ) -> FinancialTransactionCategory | None:
        if value is None:
            return None
        normalized = str(getattr(value, "value", value)).strip()
        mapping = {
            "BOOKING_INCOME": FinancialTransactionCategory.BOOKING_PAYMENT,
            "BOOKING_PAYMENT": FinancialTransactionCategory.BOOKING_PAYMENT,
            "BOOKING_REFUND": FinancialTransactionCategory.BOOKING_REFUND,
            "WALLET_CREDIT": FinancialTransactionCategory.WALLET_CREDIT,
            "WALLET_DEBIT": FinancialTransactionCategory.WALLET_DEBIT,
            "VENDOR_PAYMENT": FinancialTransactionCategory.VENDOR_PAYMENT,
            "TRANSFER": FinancialTransactionCategory.TRANSFER,
            "ADJUSTMENT": FinancialTransactionCategory.ADJUSTMENT,
            "REFERRAL_INCOME": FinancialTransactionCategory.REFERRAL_INCOME,
            "REFERRAL_REWARD": FinancialTransactionCategory.REFERRAL_REWARD,
        }
        key = normalized.upper()
        if key in mapping:
            return mapping[key]
        try:
            return FinancialTransactionCategory(normalized)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Unsupported transaction category: {value}",
            ) from exc

    @staticmethod
    def normalize_status(value: str | None) -> FinancialTransactionStatus:
        if value is None:
            return FinancialTransactionStatus.COMPLETED
        normalized = value.strip().upper()
        try:
            return FinancialTransactionStatus(normalized)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Unsupported transaction status: {value}",
            ) from exc

    @staticmethod
    def normalize_payment_method(value: str | None):
        if value is None:
            return None
        normalized = value.strip().upper()
        try:
            return PaymentMethod(normalized)
        except ValueError:
            return PaymentMethod.OTHER

    @staticmethod
    def _resolve_expense_type(value: Any, category: Any, vendor_id: uuid.UUID | None) -> FinancialExpenseType:
        raw_type = getattr(value, "value", value)
        if raw_type:
            try:
                return FinancialExpenseType(str(raw_type).strip().upper())
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=f"Unsupported expense type: {raw_type}",
                ) from exc

        raw_category = getattr(category, "value", category)
        normalized_category = str(raw_category or "").strip().upper().replace(" ", "_")
        if normalized_category in {"VENDOR", "VENDOR_PAYMENT"} or vendor_id:
            return FinancialExpenseType.VENDOR_PAYMENT
        if normalized_category in {"HOTEL", "HOTEL_EXPENSE"}:
            return FinancialExpenseType.HOTEL
        if normalized_category in {"VEHICLE", "VEHICLE_EXPENSE"}:
            return FinancialExpenseType.VEHICLE
        if normalized_category in {
            "OTHER",
            "MISCELLANEOUS",
            "MISCELLANEOUS_EXPENSE",
            "BOOKING_REFUND",
            "WALLET_DEBIT",
        }:
            return FinancialExpenseType.OTHER
        return FinancialExpenseType.OFFICE_EXPENDITURE

    @staticmethod
    def _category_for_expense(expense_type: FinancialExpenseType) -> FinancialTransactionCategory:
        if expense_type == FinancialExpenseType.VENDOR_PAYMENT:
            return FinancialTransactionCategory.VENDOR_PAYMENT
        return FinancialTransactionCategory.ADJUSTMENT

    def _validate_transaction_references(self, transaction: FinancialTransaction) -> None:
        booking = self.db.get(Booking, transaction.booking_id) if transaction.booking_id else None
        if transaction.booking_id and booking is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booking not found.")
        customer = self.db.get(Account, transaction.customer_id) if transaction.customer_id else None
        if transaction.customer_id and customer is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Customer not found.")
        if booking and customer and booking.customer_id != customer.id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="The selected customer does not belong to the selected booking.",
            )
        if transaction.vendor_id and self.db.get(Vendor, transaction.vendor_id) is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vendor not found.")
        if transaction.hotel_id and self.db.get(Hotel, transaction.hotel_id) is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Hotel not found.")
        if transaction.vehicle_id and self.db.get(Vehicle, transaction.vehicle_id) is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vehicle not found.")

    @staticmethod
    def _ensure_transaction_editable(transaction: FinancialTransaction, actor: Account) -> None:
        is_approved_expense = (
            transaction.transaction_type == FinancialTransactionType.EXPENSE
            and transaction.expense_approval_status != FinancialExpenseApprovalStatus.PENDING.value
        )
        if is_approved_expense and actor.role != AccountRole.ADMIN:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only an admin can edit or delete an approved expense.",
            )

    def create_transaction(self, payload: Any, actor: Account) -> FinancialTransaction:
        raw_transaction_type = getattr(payload, "transaction_type", None)
        transaction_type = self.normalize_transaction_type(raw_transaction_type)
        category_value = getattr(payload, "category", None)
        if category_value is None:
            legacy_type = getattr(raw_transaction_type, "value", raw_transaction_type)
            if str(legacy_type).strip().upper() not in {"INCOME", "EXPENSE"}:
                category_value = str(legacy_type)
        expense_type = None
        approval_status = None
        if transaction_type == FinancialTransactionType.EXPENSE:
            expense_type = self._resolve_expense_type(
                getattr(payload, "expense_type", None),
                category_value,
                getattr(payload, "vendor_id", None),
            )
            if expense_type == FinancialExpenseType.VENDOR_PAYMENT and getattr(payload, "vendor_id", None) is None:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="Select a vendor for vendor expenses.",
                )
            if expense_type == FinancialExpenseType.HOTEL and getattr(payload, "hotel_id", None) is None:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="Select a hotel for hotel expenses.",
                )
            if expense_type == FinancialExpenseType.VEHICLE and getattr(payload, "vehicle_id", None) is None:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="Select a vehicle for vehicle expenses.",
                )
            legacy_category = str(getattr(category_value, "value", category_value) or "").strip().upper()
            if (
                getattr(payload, "expense_type", None) is None
                and legacy_category in {"BOOKING_REFUND", "WALLET_DEBIT"}
            ):
                category = self.normalize_category(category_value)
            else:
                category = self._category_for_expense(expense_type)
            approval_status = FinancialExpenseApprovalStatus.PENDING.value
        else:
            if (
                getattr(payload, "expense_type", None) is not None
                or getattr(payload, "hotel_id", None) is not None
                or getattr(payload, "vehicle_id", None) is not None
            ):
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="Expense type, hotel, and vehicle references can only be used for expenses.",
                )
        if transaction_type != FinancialTransactionType.EXPENSE:
            category = self.normalize_category(category_value)
        amount = Decimal(str(getattr(payload, "amount")))
        if amount <= 0:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Amount must be greater than zero.")

        metadata = {}
        if getattr(payload, "vendor_id", None) is not None:
            metadata["vendor_id"] = str(payload.vendor_id)
        if getattr(payload, "booking_id", None) is not None:
            metadata["booking_id"] = str(payload.booking_id)
        if getattr(payload, "customer_id", None) is not None:
            metadata["customer_id"] = str(payload.customer_id)
        if getattr(payload, "hotel_id", None) is not None:
            metadata["hotel_id"] = str(payload.hotel_id)
        if getattr(payload, "vehicle_id", None) is not None:
            metadata["vehicle_id"] = str(payload.vehicle_id)

        transaction = FinancialTransaction(
            transaction_code=f"FT-{uuid.uuid4().hex[:20].upper()}",
            transaction_type=transaction_type,
            amount=amount,
            currency=getattr(payload, "currency", "INR") or "INR",
            payment_method=self.normalize_payment_method(getattr(payload, "payment_method", None)),
            category=category,
            description=getattr(payload, "description", None),
            reference=getattr(payload, "reference", None),
            vendor_id=getattr(payload, "vendor_id", None),
            booking_id=getattr(payload, "booking_id", None),
            customer_id=getattr(payload, "customer_id", None),
            expense_type=expense_type.value if expense_type else None,
            expense_approval_status=approval_status,
            hotel_id=getattr(payload, "hotel_id", None),
            vehicle_id=getattr(payload, "vehicle_id", None),
            metadata_=metadata or None,
            transaction_date=getattr(payload, "transaction_date", None) or datetime.now(timezone.utc),
            created_by_account_id=actor.id,
            status=self.normalize_status(getattr(payload, "status", None)),
        )
        self._validate_transaction_references(transaction)
        self.db.add(transaction)
        payment_amount = self._booking_payment_amount(transaction)
        if transaction.booking_id is not None and payment_amount:
            self.db.flush()
            self.reconcile_booking_financials({transaction.booking_id})
        self.db.commit()
        self.db.refresh(transaction)
        return transaction

    def get_transaction(self, transaction_id: uuid.UUID) -> FinancialTransaction:
        transaction = self.db.query(FinancialTransaction).filter(FinancialTransaction.id == transaction_id).one_or_none()
        if not transaction:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Financial transaction not found.")
        return transaction

    def list_transactions(
        self,
        *,
        transaction_type: str | None = None,
        category: str | None = None,
        status: str | None = None,
        approval_status: str | None = None,
        booking_id: uuid.UUID | None = None,
        customer_id: uuid.UUID | None = None,
        vendor_id: uuid.UUID | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        search: str | None = None,
        page: int = 1,
        page_size: int = 20,
        exclude_vendor_transactions: bool = False,
    ) -> dict[str, Any]:
        query = self.db.query(FinancialTransaction).options(
            joinedload(FinancialTransaction.booking),
            joinedload(FinancialTransaction.created_by_account),
            joinedload(FinancialTransaction.customer),
            joinedload(FinancialTransaction.vendor),
            joinedload(FinancialTransaction.hotel),
            joinedload(FinancialTransaction.vehicle),
            joinedload(FinancialTransaction.approved_by_account),
        )
        if transaction_type:
            normalized_type = transaction_type.strip().upper()
            if normalized_type in {"INCOME", "EXPENSE"}:
                query = query.filter(
                    FinancialTransaction.transaction_type == self.normalize_transaction_type(normalized_type)
                )
            else:
                query = query.filter(
                    FinancialTransaction.category == self.normalize_category(normalized_type)
                )
        if category:
            query = query.filter(FinancialTransaction.category == self.normalize_category(category))
        if status:
            query = query.filter(FinancialTransaction.status == self.normalize_status(status))
        if approval_status:
            normalized_approval_status = approval_status.strip().upper()
            if normalized_approval_status not in {value.value for value in FinancialExpenseApprovalStatus}:
                raise HTTPException(
                    status_code=422,
                    detail=f"Unsupported expense approval status: {approval_status}",
                )
            query = query.filter(FinancialTransaction.expense_approval_status == normalized_approval_status)
        if booking_id:
            query = query.filter(FinancialTransaction.booking_id == booking_id)
        if customer_id:
            query = query.filter(FinancialTransaction.customer_id == customer_id)
        if exclude_vendor_transactions:
            query = query.filter(
                FinancialTransaction.vendor_id.is_(None),
                or_(
                    FinancialTransaction.category.is_(None),
                    FinancialTransaction.category != FinancialTransactionCategory.VENDOR_PAYMENT,
                ),
            )
        if vendor_id:
            query = query.filter(FinancialTransaction.vendor_id == vendor_id)
        if start_date:
            query = query.filter(FinancialTransaction.transaction_date >= datetime.combine(start_date, datetime.min.time()))
        if end_date:
            query = query.filter(FinancialTransaction.transaction_date <= datetime.combine(end_date, datetime.max.time()))
        if search:
            term = f"%{search}%"
            query = query.filter(
                or_(
                    FinancialTransaction.category.ilike(term),
                    FinancialTransaction.description.ilike(term),
                    FinancialTransaction.reference.ilike(term),
                    FinancialTransaction.transaction_code.ilike(term),
                )
            )
        query = query.order_by(FinancialTransaction.transaction_date.desc(), FinancialTransaction.created_at.desc())
        total = query.count()
        items = query.offset((page - 1) * page_size).limit(page_size).all()
        return {
            "items": items,
            "page": page,
            "page_size": page_size,
            "total_items": total,
            "total_pages": (total + page_size - 1) // page_size if total else 0,
        }

    def update_transaction(self, transaction_id: uuid.UUID, payload: Any, actor: Account) -> FinancialTransaction:
        transaction = self.get_transaction(transaction_id)
        self._ensure_transaction_editable(transaction, actor)
        previous_booking_id = transaction.booking_id
        previous_payment_amount = self._booking_payment_amount(transaction)
        previous_type = transaction.transaction_type
        fields_set = getattr(payload, "model_fields_set", set())
        if payload.amount is not None:
            amount = Decimal(str(payload.amount))
            if amount <= 0:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Amount must be greater than zero.")
            transaction.amount = amount
        if payload.transaction_type is not None:
            transaction.transaction_type = self.normalize_transaction_type(payload.transaction_type)
        if payload.category is not None and transaction.transaction_type != FinancialTransactionType.EXPENSE:
            transaction.category = self.normalize_category(payload.category)
        if payload.description is not None:
            transaction.description = payload.description
        if payload.transaction_date is not None:
            transaction.transaction_date = payload.transaction_date
        if payload.status is not None:
            transaction.status = self.normalize_status(payload.status)
        if payload.currency is not None:
            transaction.currency = payload.currency
        if payload.payment_method is not None:
            transaction.payment_method = self.normalize_payment_method(payload.payment_method)
        if payload.vendor_id is not None:
            transaction.vendor_id = payload.vendor_id
        if payload.booking_id is not None:
            transaction.booking_id = payload.booking_id
        if payload.customer_id is not None:
            transaction.customer_id = payload.customer_id
        if payload.reference is not None:
            transaction.reference = payload.reference
        for field in ("vendor_id", "booking_id", "customer_id", "hotel_id", "vehicle_id"):
            if field in fields_set:
                setattr(transaction, field, getattr(payload, field))

        if transaction.transaction_type == FinancialTransactionType.EXPENSE:
            if previous_type != FinancialTransactionType.EXPENSE:
                transaction.expense_approval_status = FinancialExpenseApprovalStatus.PENDING.value
                transaction.approved_by_account_id = None
                transaction.approved_at = None
            expense_type = self._resolve_expense_type(
                payload.expense_type if "expense_type" in fields_set else transaction.expense_type,
                payload.category if payload.category is not None else transaction.category,
                transaction.vendor_id,
            )
            transaction.expense_type = expense_type.value
            transaction.category = self._category_for_expense(expense_type)
            if expense_type == FinancialExpenseType.VENDOR_PAYMENT and transaction.vendor_id is None:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Select a vendor for vendor expenses.")
            if expense_type == FinancialExpenseType.HOTEL and transaction.hotel_id is None:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Select a hotel for hotel expenses.")
            if expense_type == FinancialExpenseType.VEHICLE and transaction.vehicle_id is None:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Select a vehicle for vehicle expenses.")
        else:
            if previous_type == FinancialTransactionType.EXPENSE:
                transaction.vendor_id = None
                transaction.hotel_id = None
                transaction.vehicle_id = None
                transaction.expense_approval_status = None
                transaction.approved_by_account_id = None
                transaction.approved_at = None
            transaction.expense_type = None

        next_payment_amount = self._booking_payment_amount(transaction)
        booking_ids_to_reconcile: set[uuid.UUID] = set()
        if previous_booking_id is not None and previous_payment_amount:
            booking_ids_to_reconcile.add(previous_booking_id)
        if transaction.booking_id is not None and next_payment_amount:
            booking_ids_to_reconcile.add(transaction.booking_id)
        if booking_ids_to_reconcile:
            self.db.flush()
            self.reconcile_booking_financials(booking_ids_to_reconcile)

        metadata = dict(transaction.metadata_ or {})
        for field in ("vendor_id", "booking_id", "customer_id", "hotel_id", "vehicle_id"):
            if field in fields_set:
                value = getattr(payload, field)
                if value is None:
                    metadata.pop(field, None)
                else:
                    metadata[field] = str(value)
        transaction.metadata_ = metadata or None
        transaction.created_by_account_id = transaction.created_by_account_id or actor.id
        self._validate_transaction_references(transaction)
        self.db.commit()
        self.db.refresh(transaction)
        return transaction

    def delete_transaction(self, transaction_id: uuid.UUID, actor: Account) -> None:
        transaction = self.get_transaction(transaction_id)
        self._ensure_transaction_editable(transaction, actor)
        payment_amount = self._booking_payment_amount(transaction)
        transaction.status = FinancialTransactionStatus.CANCELLED
        if transaction.booking_id is not None and payment_amount:
            self.db.flush()
            self.reconcile_booking_financials({transaction.booking_id})
        self.db.commit()

    def approve_expense(self, transaction_id: uuid.UUID, actor: Account) -> FinancialTransaction:
        transaction = self.get_transaction(transaction_id)
        if transaction.transaction_type != FinancialTransactionType.EXPENSE:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Only expense transactions can be approved.",
            )
        if transaction.expense_approval_status == FinancialExpenseApprovalStatus.APPROVED.value:
            return transaction
        if not transaction.expense_type:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This expense is missing its expense type and cannot be approved.",
            )
        transaction.expense_approval_status = FinancialExpenseApprovalStatus.APPROVED.value
        transaction.approved_by_account_id = actor.id
        transaction.approved_at = datetime.now(timezone.utc)
        self.db.commit()
        self.db.refresh(transaction)
        return transaction

    def get_transaction_voucher(self, transaction_id: uuid.UUID) -> tuple[str, bytes]:
        transaction = self.get_transaction(transaction_id)
        filename = f"{transaction.transaction_code}-voucher"
        return filename, build_financial_voucher_pdf(transaction)

    def get_summary(self, start_date: date | None = None, end_date: date | None = None) -> dict[str, Decimal | str | None]:
        query = self.db.query(FinancialTransaction).filter(FinancialTransaction.status == FinancialTransactionStatus.COMPLETED)
        if start_date:
            query = query.filter(FinancialTransaction.transaction_date >= datetime.combine(start_date, datetime.min.time()))
        if end_date:
            query = query.filter(FinancialTransaction.transaction_date <= datetime.combine(end_date, datetime.max.time()))

        transactions = query.all()
        income = Decimal("0")
        expenses = net_vendor_payment_expenses(self.db, start_date=start_date, end_date=end_date)
        referral_income = Decimal("0")
        for transaction in transactions:
            category = transaction.category
            if (
                transaction.transaction_type == FinancialTransactionType.EXPENSE
                and transaction.expense_type
                and transaction.expense_approval_status != FinancialExpenseApprovalStatus.APPROVED.value
            ):
                continue
            if category in {
                FinancialTransactionCategory.BOOKING_PAYMENT,
                FinancialTransactionCategory.WALLET_CREDIT,
            }:
                income += transaction.amount
            elif category == FinancialTransactionCategory.REFERRAL_REWARD:
                referral_income += transaction.amount
                income += transaction.amount
            elif category in {
                FinancialTransactionCategory.REFERRAL_INCOME,
                FinancialTransactionCategory.BOOKING_REFUND,
            }:
                expenses += transaction.amount
            elif category in {FinancialTransactionCategory.ADJUSTMENT, FinancialTransactionCategory.WALLET_DEBIT}:
                expenses += transaction.amount
        net = income - expenses
        return {
            "total_income": income,
            "total_expenses": expenses,
            "referral_income": referral_income,
            "net_profit_loss": net,
        }

    def build_report(self, report_type: str, start_date: date | None = None, end_date: date | None = None) -> dict[str, Any]:
        query = self.db.query(FinancialTransaction).filter(FinancialTransaction.status == FinancialTransactionStatus.COMPLETED)
        if start_date:
            query = query.filter(FinancialTransaction.transaction_date >= datetime.combine(start_date, datetime.min.time()))
        if end_date:
            query = query.filter(FinancialTransaction.transaction_date <= datetime.combine(end_date, datetime.max.time()))

        normalized = (report_type or "income").strip().lower()
        includes_expense_activity = normalized not in {"income", "referral_income"}
        if includes_expense_activity:
            query = query.filter(
                or_(
                    FinancialTransaction.category != FinancialTransactionCategory.VENDOR_PAYMENT,
                    FinancialTransaction.external_reference.is_(None),
                    ~FinancialTransaction.external_reference.like("reversal:%"),
                )
            )
        if normalized == "income":
            query = query.filter(
                FinancialTransaction.category.in_(
                    [
                        FinancialTransactionCategory.BOOKING_PAYMENT,
                        FinancialTransactionCategory.REFERRAL_REWARD,
                        FinancialTransactionCategory.WALLET_CREDIT,
                    ]
                )
            )
        elif normalized == "expenses":
            query = query.filter(
                FinancialTransaction.category.in_(
                    [
                        FinancialTransactionCategory.VENDOR_PAYMENT,
                        FinancialTransactionCategory.ADJUSTMENT,
                        FinancialTransactionCategory.WALLET_DEBIT,
                        FinancialTransactionCategory.BOOKING_REFUND,
                    ]
                )
            )
            query = query.filter(
                or_(
                    FinancialTransaction.expense_type.is_(None),
                    FinancialTransaction.expense_approval_status == FinancialExpenseApprovalStatus.APPROVED.value,
                )
            )
        elif normalized == "referral_income":
            query = query.filter(FinancialTransaction.category == FinancialTransactionCategory.REFERRAL_REWARD)
        else:
            query = query.filter(
                FinancialTransaction.category.in_(
                    [
                        FinancialTransactionCategory.BOOKING_PAYMENT,
                        FinancialTransactionCategory.VENDOR_PAYMENT,
                        FinancialTransactionCategory.REFERRAL_REWARD,
                        FinancialTransactionCategory.WALLET_CREDIT,
                        FinancialTransactionCategory.ADJUSTMENT,
                        FinancialTransactionCategory.WALLET_DEBIT,
                        FinancialTransactionCategory.BOOKING_REFUND,
                    ]
                )
            )
            query = query.filter(
                or_(
                    FinancialTransaction.expense_type.is_(None),
                    FinancialTransaction.expense_approval_status == FinancialExpenseApprovalStatus.APPROVED.value,
                )
            )

        rows = []
        for item in query.order_by(FinancialTransaction.transaction_date.desc()).all():
            rows.append(
                {
                    "id": str(item.id),
                    "transaction_code": item.transaction_code,
                    "transaction_type": item.transaction_type.value,
                    "category": item.category.value if item.category else None,
                    "amount": str(item.amount),
                    "currency": item.currency,
                    "description": item.description,
                    "transaction_date": item.transaction_date.isoformat(),
                    "status": item.status.value,
                }
            )

        report_amount = sum((Decimal(row["amount"]) for row in rows), Decimal("0"))
        if includes_expense_activity:
            report_amount += net_vendor_payment_expenses(
                self.db,
                start_date=start_date,
                end_date=end_date,
            ) - sum(
                (
                    Decimal(row["amount"])
                    for row in rows
                    if row["category"] == FinancialTransactionCategory.VENDOR_PAYMENT.value
                ),
                Decimal("0"),
            )
        totals = {"amount": report_amount}
        if normalized == "income":
            totals = {"income": report_amount}
        elif normalized == "expenses":
            totals = {"expenses": report_amount}
        elif normalized == "referral_income":
            totals = {"referral_income": report_amount}

        return {"report_type": normalized, "rows": rows, "totals": totals}

    @staticmethod
    def export_csv(report_rows: list[dict]) -> str:
        output = io.StringIO()
        fieldnames = ["transaction_code", "transaction_type", "category", "amount", "currency", "description", "transaction_date", "status"]
        writer = csv.DictWriter(output, fieldnames=fieldnames)
        writer.writeheader()
        for row in report_rows:
            writer.writerow({key: row.get(key, "") for key in fieldnames})
        return output.getvalue()

    @staticmethod
    def export_pdf(report_rows: list[dict], report_type: str) -> bytes:
        buffer = io.BytesIO()
        doc = SimpleDocTemplate(buffer, pagesize=letter)
        elements: list[Any] = [Paragraph(f"Finance report: {report_type.upper()}"), Spacer(1, 18)]
        data = [["Code", "Type", "Category", "Amount", "Date", "Status"]]
        for row in report_rows:
            data.append([
                row.get("transaction_code", ""),
                row.get("transaction_type", ""),
                row.get("category", ""),
                row.get("amount", "0"),
                row.get("transaction_date", ""),
                row.get("status", ""),
            ])
        table = full_width_table(
            data,
            [80, 70, 100, 65, 75, 78],
            width=doc.width,
        )
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.grey),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.whitesmoke),
            ("GRID", (0, 0), (-1, -1), 1, colors.black),
            ("ALIGN", (3, 1), (3, -1), "RIGHT"),
        ]))
        elements.append(table)
        doc.build(elements)
        return buffer.getvalue()

    @staticmethod
    def export_excel(report_rows: list[dict]) -> bytes:
        csv_blob = FinancialTransactionService.export_csv(report_rows)
        return csv_blob.encode("utf-8")
