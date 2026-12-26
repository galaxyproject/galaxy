"""Add composite index on job(user_id, update_time), drop ix_job_user_id.

Revision ID: 185e7c27e597
Revises: fa5e55c14f6e
Create Date: 2026-10-27
"""

from galaxy.model.migrations.util import (
    create_index,
    drop_index,
)

revision = "185e7c27e597"
down_revision = "fa5e55c14f6e"
branch_labels = None
depends_on = None

table_name = "job"
composite_index_name = "ix_job_user_id_update_time"
user_id_index_name = "ix_job_user_id"


def upgrade() -> None:
    # Job listing queries filter by user_id and sort by update_time. Without this
    # composite index, a selective extra filter (e.g. a tool_id search) makes the
    # planner walk the whole update_time index instead of the user's own jobs.
    create_index(composite_index_name, table_name, ["user_id", "update_time"])
    # The composite index's leading column covers user_id lookups.
    drop_index(user_id_index_name, table_name)


def downgrade() -> None:
    create_index(user_id_index_name, table_name, ["user_id"])
    drop_index(composite_index_name, table_name)
