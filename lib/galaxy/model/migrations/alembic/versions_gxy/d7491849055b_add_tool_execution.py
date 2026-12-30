"""add tool_execution table and its job and workflow_invocation_step columns

Revision ID: d7491849055b
Revises: ee1d1a3bdc65
Create Date: 2026-12-21 12:00:00.000000

"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from galaxy.model.database_object_names import (
    build_foreign_key_name,
    build_index_name,
)
from galaxy.model.migrations.util import (
    add_column,
    create_foreign_key,
    create_index,
    create_table,
    drop_column,
    drop_index,
    drop_table,
    transaction,
)

# revision identifiers, used by Alembic.
revision = "d7491849055b"
down_revision = "ee1d1a3bdc65"
branch_labels = None
depends_on = None

table_name = "tool_execution"
column_name = "tool_execution_id"
linked_table_names = ("job", "workflow_invocation_step")


def upgrade() -> None:
    with transaction():
        create_table(
            table_name,
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("create_time", sa.DateTime),
            sa.Column("update_time", sa.DateTime),
            sa.Column("tool_source_id", sa.Integer, sa.ForeignKey("tool_source.id"), index=True, nullable=False),
            sa.Column("history_id", sa.Integer, sa.ForeignKey("history.id"), index=True, nullable=False),
            sa.Column("tool_request_id", sa.Integer, sa.ForeignKey("tool_request.id"), index=True),
            sa.Column("tool_state", sa.JSON().with_variant(JSONB, "postgresql")),
            sa.Column("tool_state_validated", sa.Boolean, nullable=False, default=False),
        )
        for linked_table_name in linked_table_names:
            add_column(linked_table_name, sa.Column(column_name, sa.Integer, default=None))
            create_foreign_key(
                build_foreign_key_name(linked_table_name, column_name),
                linked_table_name,
                table_name,
                [column_name],
                ["id"],
            )
            create_index(build_index_name(linked_table_name, column_name), linked_table_name, [column_name])


def downgrade() -> None:
    with transaction():
        for linked_table_name in linked_table_names:
            drop_index(build_index_name(linked_table_name, column_name), linked_table_name)
            drop_column(linked_table_name, column_name)
        drop_table(table_name)
