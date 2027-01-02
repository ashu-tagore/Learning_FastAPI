"""who caused a model call

Revision ID: 0027
Revises: 0026
Create Date: 2027-01-02 12:30:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0027"
down_revision: str | Sequence[str] | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    # Older calls keep no name. People were told that the cost log knows nobody.
    # Column and reference in one statement: Postgres then knows that every value is null, and
    # doesn't make writers wait while it checks the table. IF NOT EXISTS, because the index
    # below leaves the transaction: after a failure there, this runs again (lesson 7.7).
    op.execute(
        "ALTER TABLE llm_calls ADD COLUMN IF NOT EXISTS user_id INTEGER"
        " REFERENCES users (id) ON DELETE SET NULL"
    )
    with op.get_context().autocommit_block():
        op.drop_index(
            "ix_llm_calls_user_created",
            table_name="llm_calls",
            postgresql_concurrently=True,
            if_exists=True,
        )
        op.create_index(
            "ix_llm_calls_user_created",
            "llm_calls",
            ["user_id", "created_at"],
            postgresql_concurrently=True,
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.get_context().autocommit_block():
        op.drop_index(
            "ix_llm_calls_user_created",
            table_name="llm_calls",
            postgresql_concurrently=True,
            if_exists=True,
        )
    op.drop_column("llm_calls", "user_id")
