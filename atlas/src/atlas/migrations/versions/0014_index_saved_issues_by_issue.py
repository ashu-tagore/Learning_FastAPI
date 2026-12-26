"""index saved issues by issue

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-26 14:30:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0014"
down_revision: str | Sequence[str] | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    # CONCURRENTLY lets people save issues while the index is built. Postgres allows it only
    # outside a transaction, so a failure isn't rolled back: it leaves an unusable index
    # behind. Dropping that first is what makes this migration safe to run again (7.7).
    with op.get_context().autocommit_block():
        op.drop_index(
            "ix_saved_issues_issue",
            table_name="saved_issues",
            postgresql_concurrently=True,
            if_exists=True,
        )
        op.create_index(
            "ix_saved_issues_issue", "saved_issues", ["issue_id"], postgresql_concurrently=True
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.get_context().autocommit_block():
        op.drop_index(
            "ix_saved_issues_issue",
            table_name="saved_issues",
            postgresql_concurrently=True,
            if_exists=True,
        )
