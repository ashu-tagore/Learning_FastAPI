"""briefs and approvals

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-27 09:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0020"
down_revision: str | Sequence[str] | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUS_BEFORE = "status IN ('queued', 'running', 'paused', 'done', 'failed', 'cancelled')"
STATUS_AFTER = (
    "status IN ('queued', 'running', 'paused', 'waiting_approval', 'done', 'rejected', "
    "'not_actionable', 'failed', 'cancelled')"
)
KIND_BEFORE = "kind IN ('task', 'model', 'tool')"
KIND_AFTER = "kind IN ('task', 'model', 'tool', 'reminder')"
UNFINISHED_BEFORE = "status IN ('queued', 'running', 'paused')"
UNFINISHED_AFTER = "status IN ('queued', 'running', 'paused', 'waiting_approval')"


def one_unfinished_run_per_issue(condition: str) -> None:
    op.drop_index("ix_agent_runs_one_unfinished", table_name="agent_runs")
    op.create_index(
        "ix_agent_runs_one_unfinished",
        "agent_runs",
        ["user_id", "repo_id", "issue_number"],
        unique=True,
        postgresql_where=sa.text(condition),
    )


def upgrade() -> None:
    """Upgrade schema."""
    op.drop_constraint("agent_runs_status_valid", "agent_runs", type_="check")
    op.create_check_constraint("agent_runs_status_valid", "agent_runs", STATUS_AFTER)
    op.drop_constraint("run_steps_kind_valid", "run_steps", type_="check")
    op.create_check_constraint("run_steps_kind_valid", "run_steps", KIND_AFTER)
    one_unfinished_run_per_issue(UNFINISHED_AFTER)

    op.create_table(
        "issue_briefs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("sections", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("script", sa.Text(), nullable=True),
        sa.Column("output", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["run_id"], ["agent_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id"),
    )
    op.create_table(
        "approvals",
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("decision", sa.String(length=10), nullable=False),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column(
            "decided_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("decision IN ('approved', 'rejected')", name="approvals_decision_valid"),
        sa.ForeignKeyConstraint(["run_id"], ["agent_runs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("run_id"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("approvals")
    op.drop_table("issue_briefs")
    op.execute(
        "UPDATE agent_runs SET status = 'cancelled'"
        " WHERE status IN ('waiting_approval', 'rejected', 'not_actionable')"
    )
    one_unfinished_run_per_issue(UNFINISHED_BEFORE)
    op.execute("DELETE FROM run_steps WHERE kind = 'reminder'")
    op.drop_constraint("run_steps_kind_valid", "run_steps", type_="check")
    op.create_check_constraint("run_steps_kind_valid", "run_steps", KIND_BEFORE)
    op.drop_constraint("agent_runs_status_valid", "agent_runs", type_="check")
    op.create_check_constraint("agent_runs_status_valid", "agent_runs", STATUS_BEFORE)
