"""Add tour package SEO, variant pricing context, brochures, FAQs and memories.

Revision ID: 5d83a1b7c2f0
Revises: f3a8c2d7b901
Create Date: 2027-01-05
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "5d83a1b7c2f0"
down_revision: Union[str, Sequence[str], None] = "f3a8c2d7b901"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("tour_packages", sa.Column("seo_title", sa.String(length=200), nullable=True))
    op.add_column("tour_packages", sa.Column("seo_description", sa.Text(), nullable=True))

    op.add_column(
        "tour_variants",
        sa.Column("pricing_basis", sa.String(length=50), server_default="Per person", nullable=False),
    )
    op.add_column(
        "tour_variants",
        sa.Column("occupancy_type", sa.String(length=100), server_default="Twin sharing", nullable=False),
    )

    op.add_column("tour_details", sa.Column("brochure_url", sa.Text(), nullable=True))
    op.add_column(
        "tour_details",
        sa.Column("faqs", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
    )
    op.add_column(
        "tour_details",
        sa.Column("travel_memories", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
    )

    op.create_table(
        "tour_package_slug_redirects",
        sa.Column("old_slug", sa.String(length=200), primary_key=True, nullable=False),
        sa.Column("package_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["package_id"], ["tour_packages.id"], ondelete="CASCADE"),
    )
    op.create_index(
        "ix_tour_package_slug_redirects_package_id",
        "tour_package_slug_redirects",
        ["package_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_tour_package_slug_redirects_package_id", table_name="tour_package_slug_redirects")
    op.drop_table("tour_package_slug_redirects")
    op.drop_column("tour_details", "travel_memories")
    op.drop_column("tour_details", "faqs")
    op.drop_column("tour_details", "brochure_url")
    op.drop_column("tour_variants", "occupancy_type")
    op.drop_column("tour_variants", "pricing_basis")
    op.drop_column("tour_packages", "seo_description")
    op.drop_column("tour_packages", "seo_title")
