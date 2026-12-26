from datetime import date, datetime, time
from decimal import Decimal

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.enums import (
    FinancialExpenseApprovalStatus,
    FinancialTransactionCategory,
    FinancialTransactionStatus,
)
from app.models.financial_transaction import FinancialTransaction


def net_vendor_payment_expenses(
    db: Session,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
) -> Decimal:
    originals = db.query(
        FinancialTransaction.id,
        FinancialTransaction.amount,
    ).filter(
        FinancialTransaction.category == FinancialTransactionCategory.VENDOR_PAYMENT,
        FinancialTransaction.status == FinancialTransactionStatus.COMPLETED,
        or_(
            FinancialTransaction.expense_type.is_(None),
            FinancialTransaction.expense_approval_status == FinancialExpenseApprovalStatus.APPROVED.value,
        ),
        or_(
            FinancialTransaction.external_reference.is_(None),
            ~FinancialTransaction.external_reference.like("reversal:%"),
        ),
    )
    if start_date:
        originals = originals.filter(
            FinancialTransaction.transaction_date >= datetime.combine(start_date, time.min)
        )
    if end_date:
        originals = originals.filter(
            FinancialTransaction.transaction_date <= datetime.combine(end_date, time.max)
        )

    reversal_rows = db.query(
        FinancialTransaction.external_reference,
        FinancialTransaction.amount,
    ).filter(
        FinancialTransaction.category == FinancialTransactionCategory.VENDOR_PAYMENT,
        FinancialTransaction.status == FinancialTransactionStatus.COMPLETED,
        FinancialTransaction.external_reference.like("reversal:%"),
        or_(
            FinancialTransaction.expense_type.is_(None),
            FinancialTransaction.expense_approval_status == FinancialExpenseApprovalStatus.APPROVED.value,
        ),
    )
    if start_date:
        reversal_rows = reversal_rows.filter(
            FinancialTransaction.transaction_date >= datetime.combine(start_date, time.min)
        )
    if end_date:
        reversal_rows = reversal_rows.filter(
            FinancialTransaction.transaction_date <= datetime.combine(end_date, time.max)
        )
    reversal_rows = reversal_rows.all()
    reversed_amounts: dict[str, Decimal] = {}
    for external_reference, amount in reversal_rows:
        original_id = external_reference.removeprefix("reversal:")
        reversed_amounts[original_id] = reversed_amounts.get(original_id, Decimal("0")) + Decimal(amount)

    total = Decimal("0")
    for transaction_id, amount in originals.all():
        remaining_amount = Decimal(amount) - reversed_amounts.get(str(transaction_id), Decimal("0"))
        if remaining_amount < 0:
            raise ValueError(f"Vendor payment {transaction_id} has reversals exceeding its original amount.")
        total += remaining_amount
    return total
