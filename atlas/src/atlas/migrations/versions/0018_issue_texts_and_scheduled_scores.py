"""issue texts and scheduled scores

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-27 07:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0018"
down_revision: str | Sequence[str] | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KINDS_BEFORE = "kind IN ('sync_repo', 'sync_issues', 'snapshot_repo', 'embed_repo')"
KINDS_AFTER = "kind IN ('sync_repo', 'sync_issues', 'snapshot_repo', 'embed_repo', 'score_fits')"


def upgrade() -> None:
    """Upgrade schema."""
    # A constant default is stored once, not in every row, so this is instant (lesson 7.7).
    op.add_column("issues", sa.Column("body", sa.Text(), server_default="", nullable=False))
    # A sync fetches only issues that changed since the last one, so the texts of all others
    # would stay empty. Start again from before GitHub existed. Not from NULL: a first sync
    # asks for open issues only, and would never learn which stored ones were closed.
    op.execute(
        "UPDATE repos SET issues_etag = NULL, issues_synced_until = '2008-01-01+00'"
        " WHERE issues_synced_until IS NOT NULL"
    )

    op.add_column(
        "issue_fits",
        sa.Column("issue_hash", sa.String(length=64), server_default="", nullable=False),
    )
    op.alter_column("issue_fits", "score", nullable=True)
    # By hand: autogenerate doesn't compare CHECK constraints.
    op.drop_constraint("jobs_kind_valid", "jobs", type_="check")
    op.create_check_constraint("jobs_kind_valid", "jobs", KINDS_AFTER)


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DELETE FROM jobs WHERE kind = 'score_fits'")
    op.drop_constraint("jobs_kind_valid", "jobs", type_="check")
    op.create_check_constraint("jobs_kind_valid", "jobs", KINDS_BEFORE)
    op.execute("DELETE FROM issue_fits WHERE score IS NULL")
    op.alter_column("issue_fits", "score", nullable=False)
    op.drop_column("issue_fits", "issue_hash")
    op.drop_column("issues", "body")
