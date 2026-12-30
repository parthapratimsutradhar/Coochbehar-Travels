"""add variant person pricing

Revision ID: k2m4n6p8r1s3
Revises: 18bed7a61d3d
Create Date: 2026-12-30

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "k2m4n6p8r1s3"
down_revision: Union[str, Sequence[str], None] = ("18bed7a61d3d", "5d83a1b7c2f0")
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "tour_variants",
        sa.Column("person_pricing", sa.JSON(), nullable=False, server_default=sa.text("'[]'")),
    )


def downgrade() -> None:
    op.drop_column("tour_variants", "person_pricing")
