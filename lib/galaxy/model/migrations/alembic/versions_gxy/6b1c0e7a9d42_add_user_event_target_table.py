"""add user_event_target table

Revision ID: 6b1c0e7a9d42
Revises: ee1d1a3bdc65
Create Date: 2026-12-09 12:00:00.000000

"""

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
)

from galaxy.model.custom_types import (
    JSONType,
    UUIDType,
)
from galaxy.model.migrations.util import (
    create_table,
    drop_table,
)

# revision identifiers, used by Alembic.
revision = "6b1c0e7a9d42"
down_revision = "ee1d1a3bdc65"
branch_labels = None
depends_on = None

table_name = "user_event_target"


def upgrade() -> None:
    create_table(
        table_name,
        Column("id", Integer, primary_key=True),
        Column("user_id", Integer, ForeignKey("galaxy_user.id"), nullable=False, index=True),
        Column("uuid", UUIDType, nullable=False, index=True, unique=True),
        Column("name", String(255), nullable=False, index=True),
        Column("description", Text),
        Column("hidden", Boolean, default=False, nullable=False),
        Column("active", Boolean, default=True, nullable=False),
        Column("purged", Boolean, default=False, nullable=False),
        Column("create_time", DateTime),
        Column("update_time", DateTime, index=True),
        Column("template_id", String(255), nullable=False, index=True),
        Column("template_version", Integer, nullable=False, index=True),
        Column("template_definition", JSONType),
        Column("template_variables", JSONType),
        Column("template_secrets", JSONType),
    )


def downgrade() -> None:
    drop_table(table_name)
