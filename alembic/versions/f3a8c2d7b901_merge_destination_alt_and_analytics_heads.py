"""Merge destination alt and analytics index migration heads.

Revision ID: f3a8c2d7b901
Revises: a3c6d9e71b42, c1d8e6a4f2b7
Create Date: 2026-12-30
"""

from typing import Sequence, Union


revision: str = "f3a8c2d7b901"
down_revision: Union[str, Sequence[str], None] = (
    "a3c6d9e71b42",
    "c1d8e6a4f2b7",
)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
