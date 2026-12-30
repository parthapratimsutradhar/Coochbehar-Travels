"""add image alt text fields

Revision ID: a3c6d9e71b42
Revises: 18bed7a61d3d
Create Date: 2026-12-30 10:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a3c6d9e71b42"
down_revision: Union[str, Sequence[str], None] = "18bed7a61d3d"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("destinations", sa.Column("image_alt", sa.Text(), nullable=True))
    op.add_column("notifications", sa.Column("image_alt", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("notifications", "image_alt")
    op.drop_column("destinations", "image_alt")
