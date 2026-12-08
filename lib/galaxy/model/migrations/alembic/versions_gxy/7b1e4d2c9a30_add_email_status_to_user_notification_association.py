"""add email_status to user_notification_association

Revision ID: 7b1e4d2c9a30
Revises: fa5e55c14f6e
Create Date: 2026-12-08 09:00:00.000000

"""

from sqlalchemy import (
    Column,
    String,
)

from galaxy.model.migrations.util import (
    add_column,
    drop_column,
)

# revision identifiers, used by Alembic.
revision = "7b1e4d2c9a30"
down_revision = "fa5e55c14f6e"
branch_labels = None
depends_on = None

table_name = "user_notification_association"
column_name = "email_status"


def upgrade():
    add_column(table_name, Column(column_name, String(16)))


def downgrade():
    drop_column(table_name, column_name)
