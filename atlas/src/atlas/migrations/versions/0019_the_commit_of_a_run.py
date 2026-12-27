"""the commit of a run

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-27 08:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0019"
down_revision: str | Sequence[str] | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "agent_runs", sa.Column("commit", sa.String(length=40), server_default="", nullable=False)
    )
    # Without its commit, a run that is waiting couldn't read a single file.
    op.execute(
        "UPDATE agent_runs SET status = 'cancelled', reason = 'Atlas was updated. Start again.',"
        " finished_at = now() WHERE status IN ('queued', 'running', 'paused')"
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("agent_runs", "commit")
