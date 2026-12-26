"""add financial expense approval and references

Revision ID: b6e4c1a9d732
Revises: 18bed7a61d3d
Create Date: 2026-12-26 23:16:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "b6e4c1a9d732"
down_revision: Union[str, Sequence[str], None] = "18bed7a61d3d"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("financial_transactions") as batch_op:
        batch_op.add_column(sa.Column("expense_type", sa.String(length=30), nullable=True))
        batch_op.add_column(sa.Column("expense_approval_status", sa.String(length=20), nullable=True))
        batch_op.add_column(sa.Column("approved_by_account_id", postgresql.UUID(as_uuid=True), nullable=True))
        batch_op.add_column(sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("hotel_id", postgresql.UUID(as_uuid=True), nullable=True))
        batch_op.add_column(sa.Column("vehicle_id", postgresql.UUID(as_uuid=True), nullable=True))
        batch_op.create_foreign_key(
            "fk_financial_transactions_approved_by_account_id_accounts",
            "accounts",
            ["approved_by_account_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_foreign_key(
            "fk_financial_transactions_hotel_id_hotels",
            "hotels",
            ["hotel_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_foreign_key(
            "fk_financial_transactions_vehicle_id_vehicles",
            "vehicles",
            ["vehicle_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_index("ix_financial_transactions_expense_type", ["expense_type"])
        batch_op.create_index("ix_financial_transactions_expense_approval_status", ["expense_approval_status"])
        batch_op.create_index("ix_financial_transactions_approved_by_account_id", ["approved_by_account_id"])
        batch_op.create_index("ix_financial_transactions_hotel_id", ["hotel_id"])
        batch_op.create_index("ix_financial_transactions_vehicle_id", ["vehicle_id"])

    op.execute(
        "UPDATE financial_transactions "
        "SET expense_approval_status = 'APPROVED' "
        "WHERE transaction_type = 'EXPENSE'"
    )


def downgrade() -> None:
    with op.batch_alter_table("financial_transactions") as batch_op:
        batch_op.drop_index("ix_financial_transactions_vehicle_id")
        batch_op.drop_index("ix_financial_transactions_hotel_id")
        batch_op.drop_index("ix_financial_transactions_approved_by_account_id")
        batch_op.drop_index("ix_financial_transactions_expense_approval_status")
        batch_op.drop_index("ix_financial_transactions_expense_type")
        batch_op.drop_constraint(
            "fk_financial_transactions_vehicle_id_vehicles",
            type_="foreignkey",
        )
        batch_op.drop_constraint(
            "fk_financial_transactions_hotel_id_hotels",
            type_="foreignkey",
        )
        batch_op.drop_constraint(
            "fk_financial_transactions_approved_by_account_id_accounts",
            type_="foreignkey",
        )
        batch_op.drop_column("vehicle_id")
        batch_op.drop_column("hotel_id")
        batch_op.drop_column("approved_at")
        batch_op.drop_column("approved_by_account_id")
        batch_op.drop_column("expense_approval_status")
        batch_op.drop_column("expense_type")
