"""add history janitor tables

Revision ID: 3c2f9a7d5e41
Revises: 7b1e4d2c9a30
Create Date: 2026-12-08 10:00:00.000000

"""

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    false,
)

from galaxy.model.custom_types import JSONType
from galaxy.model.migrations.util import (
    create_table,
    drop_table,
    transaction,
)

# revision identifiers, used by Alembic.
revision = "3c2f9a7d5e41"
down_revision = "7b1e4d2c9a30"
branch_labels = None
depends_on = None

janitor_table = "history_janitor"
run_table = "history_janitor_run"


def upgrade():
    with transaction():
        create_table(
            janitor_table,
            Column("id", Integer, primary_key=True),
            Column("history_id", Integer, ForeignKey("history.id"), index=True, nullable=False),
            Column("user_id", Integer, ForeignKey("galaxy_user.id"), index=True, nullable=False),
            Column("history_update_time", DateTime, nullable=False),
            Column("state", String(32), index=True, nullable=False),
            Column("warned_at", DateTime, nullable=False),
            Column("warning_dispatched_at", DateTime),
            Column("reminded_at", DateTime),
            Column("reminder_dispatched_at", DateTime),
            Column("scheduled_deletion_at", DateTime, index=True),
            Column("email_failures", Integer, nullable=False, server_default="0"),
            Column("deleted_at", DateTime),
            Column("purged_at", DateTime),
            Column("closed_at", DateTime, index=True),
            Column(
                "warning_notification_id",
                Integer,
                ForeignKey("notification.id", ondelete="SET NULL"),
                index=True,
            ),
            Column(
                "reminder_notification_id",
                Integer,
                ForeignKey("notification.id", ondelete="SET NULL"),
                index=True,
            ),
            Column("size_at_deletion", BigInteger),
            Column("source", String(32), nullable=False, server_default="janitor"),
            Column("create_time", DateTime),
            Column("update_time", DateTime),
        )
        create_table(
            run_table,
            Column("id", Integer, primary_key=True),
            Column("kind", String(16), index=True, nullable=False),
            Column("started_at", DateTime, index=True, nullable=False),
            Column("finished_at", DateTime, index=True),
            Column("mode", String(16), nullable=False),
            Column("manual", Boolean, nullable=False, server_default=false()),
            Column("triggered_by", Integer, ForeignKey("galaxy_user.id")),
            Column("stats", JSONType),
            Column("error", Text),
        )


def downgrade():
    with transaction():
        drop_table(run_table)
        drop_table(janitor_table)
