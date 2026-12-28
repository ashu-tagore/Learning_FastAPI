"""tokens read from the prompt cache

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-28 04:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0024"
down_revision: str | Sequence[str] | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    # A default in the database: rows from before, and the old version of the code that still
    # runs during a deploy, know nothing of this column.
    op.add_column(
        "llm_calls",
        sa.Column("cached_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("llm_calls", "cached_tokens")
