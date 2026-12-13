"""merge homepage and current schema heads

Revision ID: 18bed7a61d3d
Revises: 2ab6d1e8c4f0, 7f4b2c9d1a80
Create Date: 2026-12-13 12:03:45.092923

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '18bed7a61d3d'
down_revision: Union[str, Sequence[str], None] = ('2ab6d1e8c4f0', '7f4b2c9d1a80')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
