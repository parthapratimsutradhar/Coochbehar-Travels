import uuid
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin_only, get_current_admin_or_staff
from app.core.enums import BookingStatus, FinancialExpenseApprovalStatus, TourType
from app.db.database import get_db
from app.models.account import Account
from app.schemas.financial_reports import (
    FinancialReportResponse,
    FinancialStatisticsResponse,
    OutstandingBookingResponse,
)
from app.schemas.financial_transaction import (
    FinancialReportDownloadRequest,
    FinancialTransactionCreate,
    FinancialTransactionResponse,
    FinancialTransactionUpdate,
    financial_transaction_response,
)
from app.schemas.base import SchemaBase
from app.schemas.pagination import PaginatedResponse, PaginationMeta
from app.schemas.response import ActionResponse, ErrorResponse, SuccessResponse
from app.services.financial_reporting_service import FinancialReportingService
from app.services.financial_transaction_service import FinancialTransactionService

router = APIRouter(
    prefix="/admin/financial",
    tags=["Admin - Financial"],
)


class ExpenseCreate(SchemaBase):
    expense_category: str
    amount: Decimal
    payment_method: str | None = None
    description: str | None = None


expenses_router = APIRouter(
    prefix="/admin/expenses",
    tags=["Admin - Expenses"],
)


@expenses_router.post(
    "",
    response_model=SuccessResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_expense_alias(
    payload: ExpenseCreate,
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
):
    transaction_payload = FinancialTransactionCreate(
        transaction_type="EXPENSE",
        category=payload.expense_category,
        amount=payload.amount,
        payment_method=payload.payment_method,
        description=payload.description,
    )
    transaction = FinancialTransactionService(db).create_transaction(transaction_payload, current_user)
    return SuccessResponse(
        message="Expense created successfully",
        data=financial_transaction_response(transaction),
    )


@expenses_router.get(
    "",
    response_model=PaginatedResponse,
)
def list_expense_alias(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
):
    del current_user
    result = FinancialTransactionService(db).list_transactions(
        transaction_type="EXPENSE",
        page=page,
        page_size=page_size,
    )
    return PaginatedResponse(
        message="Expenses fetched successfully",
        data=[financial_transaction_response(item) for item in result["items"]],
        pagination=PaginationMeta(
            current_page=result["page"],
            page_size=result["page_size"],
            total_items=result["total_items"],
            total_pages=result["total_pages"],
            has_next=result["page"] < result["total_pages"],
            has_previous=result["page"] > 1,
        ),
    )


@router.post(
    "/transactions",
    response_model=ActionResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        422: {"model": ErrorResponse},
    },
    summary="Create a transaction (income or expense)",
    description="Create a booking, refund, payout, or vendor payment entry with the required debit/credit ledger records.",
)
def create_transaction(
    payload: FinancialTransactionCreate,
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
):
    service = FinancialTransactionService(db)
    service.create_transaction(payload, current_user)
    return ActionResponse(message="Financial transaction created successfully")


@router.get(
    "/transactions/{transaction_id}/voucher.pdf",
    response_class=Response,
    summary="Download a transaction voucher",
)
def download_transaction_voucher(
    transaction_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
) -> Response:
    del current_user
    filename, pdf_content = FinancialTransactionService(db).get_transaction_voucher(transaction_id)
    return Response(
        content=pdf_content,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}.pdf"'},
    )


@router.post(
    "/transactions/{transaction_id}/approve",
    response_model=ActionResponse,
    status_code=status.HTTP_200_OK,
    responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
    summary="Approve a pending expense",
)
def approve_expense_transaction(
    transaction_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_only),
):
    FinancialTransactionService(db).approve_expense(transaction_id, current_user)
    return ActionResponse(message="Expense approved successfully")


@router.get(
    "/transactions",
    response_model=PaginatedResponse[FinancialTransactionResponse],
    status_code=status.HTTP_200_OK,
    responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}, 422: {"model": ErrorResponse}},
    summary="List financial transactions with filters and search",
    description="Returns paginated financial transactions filtered by type, status, category, related entity, and date range with optional text search.",
)
def list_transactions(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    transaction_type: str | None = Query(default=None),
    category: str | None = Query(default=None),
    status: str | None = Query(default=None),
    approval_status: FinancialExpenseApprovalStatus | None = Query(default=None),
    booking_id: uuid.UUID | None = Query(default=None),
    customer_id: uuid.UUID | None = Query(default=None),
    vendor_id: uuid.UUID | None = Query(default=None),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    search: str | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
):
    service = FinancialTransactionService(db)
    result = service.list_transactions(
        transaction_type=transaction_type,
        category=category,
        status=status,
        approval_status=approval_status.value if approval_status else None,
        booking_id=booking_id,
        customer_id=customer_id,
        vendor_id=vendor_id,
        start_date=start_date,
        end_date=end_date,
        search=search,
        page=page,
        page_size=page_size,
    )
    return PaginatedResponse(
        message="Financial transactions fetched successfully",
        data=[financial_transaction_response(item) for item in result["items"]],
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
    "/outstanding-bookings",
    response_model=PaginatedResponse[OutstandingBookingResponse],
    status_code=status.HTTP_200_OK,
    responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}, 422: {"model": ErrorResponse}},
    summary="List bookings with amounts still due",
    description="Returns paginated, collectible booking balances with customer, status, date, due-range, and search filters.",
)
def list_outstanding_bookings(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    customer_id: uuid.UUID | None = Query(default=None),
    booking_status: BookingStatus | None = Query(default=None, alias="status"),
    tour_type: TourType | None = Query(default=None),
    start_date: date | None = Query(default=None, description="Inclusive booking creation date lower bound."),
    end_date: date | None = Query(default=None, description="Inclusive booking creation date upper bound."),
    departure_start_date: date | None = Query(default=None),
    departure_end_date: date | None = Query(default=None),
    min_due: Decimal | None = Query(default=None, ge=0),
    max_due: Decimal | None = Query(default=None, ge=0),
    search: str | None = Query(default=None, min_length=1, max_length=100),
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
):
    del current_user
    if start_date and end_date and start_date > end_date:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="start_date cannot be after end_date.")
    if departure_start_date and departure_end_date and departure_start_date > departure_end_date:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="departure_start_date cannot be after departure_end_date.",
        )
    if min_due is not None and max_due is not None and min_due > max_due:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="min_due cannot be greater than max_due.")

    items, total_items = FinancialReportingService(db).list_outstanding_bookings(
        page=page,
        page_size=page_size,
        customer_id=customer_id,
        booking_status=booking_status,
        tour_type=tour_type,
        start_date=start_date,
        end_date=end_date,
        departure_start_date=departure_start_date,
        departure_end_date=departure_end_date,
        min_due=min_due,
        max_due=max_due,
        search=search,
    )
    total_pages = (total_items + page_size - 1) // page_size
    return PaginatedResponse(
        message="Outstanding bookings fetched successfully",
        data=items,
        pagination=PaginationMeta(
            current_page=page,
            page_size=page_size,
            total_items=total_items,
            total_pages=total_pages,
            has_next=page < total_pages,
            has_previous=page > 1,
        ),
    )


@router.get(
    "/reports",
    response_model=SuccessResponse[FinancialReportResponse],
    status_code=status.HTTP_200_OK,
    responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}, 422: {"model": ErrorResponse}},
    summary="Generate financial reports including income, expenses, and referral income",
    description="Builds an aggregate report for income, expenses, or referral income within the selected period and returns the normalized totals and rows.",
)
def generate_reports(
    report_type: str = Query(default="income", description="income, expenses, referral_income, all"),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
):
    service = FinancialTransactionService(db)
    report = service.build_report(report_type, start_date=start_date, end_date=end_date)
    return SuccessResponse(message="Financial report generated successfully", data=report)


@router.get(
    "/statistics",
    response_model=SuccessResponse[FinancialStatisticsResponse],
    status_code=status.HTTP_200_OK,
    responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}, 422: {"model": ErrorResponse}},
    summary="View total income, total expenses, and net profit or loss for a selected period",
    description="Returns summary totals for the chosen reporting window, including income, expenses, referral income, and net profit or loss.",
)
def financial_statistics(
    period: str = Query(default="monthly", description="daily, weekly, monthly, yearly"),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
):
    service = FinancialTransactionService(db)
    if start_date and end_date and start_date > end_date:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="start_date cannot be after end_date.")
    summary = service.get_summary(start_date=start_date, end_date=end_date)
    period_summary = {
        "period": period,
        "start_date": start_date.isoformat() if start_date else None,
        "end_date": end_date.isoformat() if end_date else None,
        "total_income": str(summary["total_income"]),
        "total_expenses": str(summary["total_expenses"]),
        "referral_income": str(summary["referral_income"]),
        "net_profit_loss": str(summary["net_profit_loss"]),
    }
    return SuccessResponse(message="Financial statistics fetched successfully", data=period_summary)


@router.put(
    "/transactions/{transaction_id}",
    response_model=ActionResponse,
    status_code=status.HTTP_200_OK,
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        422: {"model": ErrorResponse},
    },
    summary="Update an existing financial transaction",
    description="Updates selected fields on a transaction while preserving the double-entry accounting constraints and validation rules.",
)
def update_transaction(
    transaction_id: uuid.UUID,
    payload: FinancialTransactionUpdate,
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
):
    service = FinancialTransactionService(db)
    service.update_transaction(transaction_id, payload, current_user)
    return ActionResponse(message="Financial transaction updated successfully")


@router.delete(
    "/transactions/{transaction_id}",
    response_model=ActionResponse,
    status_code=status.HTTP_200_OK,
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
    },
    summary="Delete a financial transaction",
    description="Deletes a financial transaction record and its associated ledger entries when permitted by the current system rules.",
)
def delete_transaction(
    transaction_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
):
    service = FinancialTransactionService(db)
    service.delete_transaction(transaction_id, current_user)
    return ActionResponse(message="Financial transaction deleted successfully")


@router.post(
    "/download",
    summary="Download financial reports in CSV, Excel, or PDF",
    description="Exports the selected financial report in CSV, Excel, or PDF format and returns it as a downloadable file attachment.",
    response_class=Response,
    responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}, 422: {"model": ErrorResponse}},
)
def download_report(
    payload: FinancialReportDownloadRequest = Body(...),
    db: Session = Depends(get_db),
    current_user: Account = Depends(get_current_admin_or_staff),
):
    report_type = payload.report_type.lower()
    report_format = payload.format.lower()
    period = payload.period.lower()

    start_obj = payload.start_date
    end_obj = payload.end_date

    if start_obj and end_obj and start_obj > end_obj:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="start_date cannot be after end_date.")

    service = FinancialTransactionService(db)
    report = service.build_report(report_type, start_date=start_obj, end_date=end_obj)
    rows = report["rows"]
    filename = f"financial_{report_type}_{period}.{report_format}"

    if report_format == "pdf":
        pdf_bytes = service.export_pdf(rows, report_type)
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    if report_format == "excel":
        excel_bytes = service.export_excel(rows)
        return Response(
            content=excel_bytes,
            media_type="application/vnd.ms-excel",
            headers={"Content-Disposition": f'attachment; filename="{filename.rsplit(".", 1)[0] + ".csv"}"'},
        )

    csv_blob = service.export_csv(rows)
    return Response(
        content=csv_blob,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
