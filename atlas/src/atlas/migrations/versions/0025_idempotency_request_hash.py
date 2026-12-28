"""which request an idempotency key belongs to

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-28 18:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0025"
down_revision: str | Sequence[str] | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    # A default in the database: the old version of the code, which still runs during a
    # deploy, knows nothing of this column. A key from before is refused with 422, not
    # answered wrongly.
    op.add_column(
        "idempotency_keys",
        sa.Column("request_hash", sa.String(64), server_default="", nullable=False),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("idempotency_keys", "request_hash")
