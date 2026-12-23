"""Add workflow step loop settings and the rounds of a loop

Revision ID: 4f0d1c9be7a3
Revises: ee1d1a3bdc65
Create Date: 2026-12-11 12:00:00.000000

"""

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Integer,
    JSON,
    String,
    text,
)

from galaxy.model.custom_types import (
    JSONType,
    UUIDType,
)
from galaxy.model.migrations.util import (
    add_column,
    create_foreign_key,
    create_index,
    create_table,
    drop_column,
    drop_constraint,
    drop_index,
    drop_table,
    transaction,
)

# revision identifiers, used by Alembic.
revision = "4f0d1c9be7a3"
down_revision = "ee1d1a3bdc65"
branch_labels = None
depends_on = None

# database object names used in this revision
workflow_step_table = "workflow_step"
round_table = "workflow_invocation_loop_round"
round_column = "loop_round_id"
# The tables whose rows may belong to one round of a loop.
round_member_tables = ("workflow_invocation_step", "workflow_invocation_output_value")


def _foreign_key_name(table_name: str) -> str:
    return f"{table_name}_{round_column}_fkey"


def _index_name(table_name: str) -> str:
    return f"ix_{table_name}_{round_column}"


def upgrade() -> None:
    with transaction():
        add_column(workflow_step_table, Column("loop", JSONType))
        create_table(
            round_table,
            Column("id", Integer, primary_key=True),
            Column("uuid", UUIDType(), nullable=False),
            Column("create_time", DateTime, nullable=False),
            Column("update_time", DateTime, nullable=False),
            Column("workflow_invocation_id", Integer, ForeignKey("workflow_invocation.id"), nullable=False, index=True),
            Column("parent_round_id", Integer, ForeignKey(f"{round_table}.id"), index=True),
            Column("element_index", Integer, nullable=False),
            Column("element_identifiers", JSON),
            Column("iteration", Integer, nullable=False),
            Column("state", String(64), nullable=False),
            Column("loop_outcome", String(64)),
            Column("inputs", JSON),
        )
        # A NULL parent_round_id never conflicts in a unique index, so loops that aren't nested need their own.
        for index_name, columns, condition in (
            ("ix_wfi_loop_round_outer", ["workflow_invocation_id"], "parent_round_id IS NULL"),
            ("ix_wfi_loop_round_nested", ["workflow_invocation_id", "parent_round_id"], "parent_round_id IS NOT NULL"),
        ):
            create_index(
                index_name,
                round_table,
                [*columns, "element_index", "iteration"],
                unique=True,
                postgresql_where=text(condition),
                sqlite_where=text(condition),
            )
        for table_name in round_member_tables:
            add_column(table_name, Column(round_column, Integer))
            create_foreign_key(_foreign_key_name(table_name), table_name, round_table, [round_column], ["id"])
            create_index(_index_name(table_name), table_name, [round_column])


def downgrade() -> None:
    with transaction():
        for table_name in round_member_tables:
            drop_index(_index_name(table_name), table_name)
            drop_constraint(_foreign_key_name(table_name), table_name)
            drop_column(table_name, round_column)
        drop_table(round_table)
        drop_column(workflow_step_table, "loop")
