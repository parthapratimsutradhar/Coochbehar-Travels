"""add home page customizer tables

Revision ID: 7f4b2c9d1a80
Revises: f5c73d0a91be
Create Date: 2026-12-13

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "7f4b2c9d1a80"
down_revision: Union[str, Sequence[str], None] = "f5c73d0a91be"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "home_page_versions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("config", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_by_account_id", sa.Uuid(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("row_version", sa.BigInteger(), server_default="1", nullable=False),
        sa.CheckConstraint(
            "status IN ('draft', 'published', 'archived')",
            name="ck_home_page_versions_status",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_account_id"],
            ["accounts.id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_home_page_versions_created_at",
        "home_page_versions",
        ["created_at"],
    )
    op.create_index(
        "ix_home_page_versions_created_by_account_id",
        "home_page_versions",
        ["created_by_account_id"],
    )
    op.create_index(
        "ix_home_page_versions_status",
        "home_page_versions",
        ["status"],
    )
    op.create_index(
        "uq_home_page_versions_single_draft",
        "home_page_versions",
        ["status"],
        unique=True,
        postgresql_where=sa.text("status = 'draft'"),
        sqlite_where=sa.text("status = 'draft'"),
    )
    op.create_index(
        "uq_home_page_versions_single_published",
        "home_page_versions",
        ["status"],
        unique=True,
        postgresql_where=sa.text("status = 'published'"),
        sqlite_where=sa.text("status = 'published'"),
    )

    op.create_table(
        "media_assets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("url", sa.String(length=1000), nullable=False),
        sa.Column("cdn_path", sa.String(length=500), nullable=False),
        sa.Column("mime_type", sa.String(length=100), nullable=False),
        sa.Column("file_size", sa.BigInteger(), nullable=False),
        sa.Column("alt_text", sa.Text(), nullable=True),
        sa.Column("uploaded_by_account_id", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(
            ["uploaded_by_account_id"],
            ["accounts.id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("url"),
        sa.UniqueConstraint("cdn_path"),
    )
    op.create_index(
        "ix_media_assets_uploaded_by_account_id",
        "media_assets",
        ["uploaded_by_account_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_media_assets_uploaded_by_account_id", table_name="media_assets")
    op.drop_table("media_assets")
    op.drop_index("uq_home_page_versions_single_published", table_name="home_page_versions")
    op.drop_index("uq_home_page_versions_single_draft", table_name="home_page_versions")
    op.drop_index("ix_home_page_versions_status", table_name="home_page_versions")
    op.drop_index("ix_home_page_versions_created_by_account_id", table_name="home_page_versions")
    op.drop_index("ix_home_page_versions_created_at", table_name="home_page_versions")
    op.drop_table("home_page_versions")
