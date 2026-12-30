"""add user_notification_channel_status table

Revision ID: a2a0bf3dbf88
Revises: ee1d1a3bdc65
Create Date: 2026-12-30 12:00:00.000000

"""

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)

from galaxy.model.migrations.util import (
    create_table,
    drop_table,
)

# revision identifiers, used by Alembic.
revision = "a2a0bf3dbf88"
down_revision = "ee1d1a3bdc65"
branch_labels = None
depends_on = None

table_name = "user_notification_channel_status"


def upgrade() -> None:
    create_table(
        table_name,
        Column("id", Integer, primary_key=True),
        Column(
            "user_notification_association_id",
            Integer,
            ForeignKey("user_notification_association.id", ondelete="CASCADE"),
            nullable=False,
        ),
        Column("channel", String(32), nullable=False),
        Column("status", String(16), nullable=False),
        Column("update_time", DateTime, nullable=False),
        UniqueConstraint(
            "user_notification_association_id", "channel", name="user_notification_channel_status_unique_channel"
        ),
    )


def downgrade() -> None:
    drop_table(table_name)
