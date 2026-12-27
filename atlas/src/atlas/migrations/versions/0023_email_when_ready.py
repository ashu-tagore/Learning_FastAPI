"""email when a brief is ready

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-27 17:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0023"
down_revision: str | Sequence[str] | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    # Off for everybody who is here already: nobody has asked for emails yet.
    op.add_column(
        "users",
        sa.Column("email_when_ready", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("users", "email_when_ready")
