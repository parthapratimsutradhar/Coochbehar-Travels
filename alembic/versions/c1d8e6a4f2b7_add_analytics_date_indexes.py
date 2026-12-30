"""Add indexes for date-filtered analytics queries.

Revision ID: c1d8e6a4f2b7
Revises: 9f2c4a7e18bd
Create Date: 2026-12-28
"""

from alembic import op


revision = "c1d8e6a4f2b7"
down_revision = "9f2c4a7e18bd"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_visitors_first_seen", "visitors", ["first_seen"], unique=False)
    op.create_index("ix_visitor_events_created_at", "visitor_events", ["created_at"], unique=False)
    op.create_index("ix_visitor_sessions_started_at", "visitor_sessions", ["started_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_visitor_sessions_started_at", table_name="visitor_sessions")
    op.drop_index("ix_visitor_events_created_at", table_name="visitor_events")
    op.drop_index("ix_visitors_first_seen", table_name="visitors")
