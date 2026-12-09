"""add workflow_invocation_completion_watch table and completion hook failure columns

Revision ID: ee1d1a3bdc65
Revises: 185e7c27e597
Create Date: 2026-12-08 12:00:00.000000

"""

import sqlalchemy as sa

from galaxy.model.migrations.util import (
    add_column,
    create_table,
    drop_column,
    drop_table,
    transaction,
)

# revision identifiers, used by Alembic.
revision = "ee1d1a3bdc65"
down_revision = "185e7c27e597"
branch_labels = None
depends_on = None

table_name = "workflow_invocation_completion_watch"
completion_table_name = "workflow_invocation_completion"


def upgrade() -> None:
    with transaction():
        create_table(
            table_name,
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column(
                "workflow_invocation_id",
                sa.Integer,
                sa.ForeignKey("workflow_invocation.id", ondelete="CASCADE"),
                unique=True,
                nullable=False,
            ),
        )
        add_column(completion_table_name, sa.Column("hooks_failed", sa.JSON))
        add_column(completion_table_name, sa.Column("hook_errors", sa.JSON))


def downgrade() -> None:
    with transaction():
        drop_column(completion_table_name, "hook_errors")
        drop_column(completion_table_name, "hooks_failed")
        drop_table(table_name)
