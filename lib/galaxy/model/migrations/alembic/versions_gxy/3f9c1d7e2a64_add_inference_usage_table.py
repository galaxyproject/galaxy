"""Add inference_usage table.

Revision ID: 3f9c1d7e2a64
Revises: fa5e55c14f6e
"""

import sqlalchemy as sa

from galaxy.model.migrations.util import (
    create_table,
    drop_table,
)

revision = "3f9c1d7e2a64"
down_revision = "fa5e55c14f6e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    create_table(
        "inference_usage",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("galaxy_user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("day", sa.Date, nullable=False, index=True),
        sa.Column("scope", sa.String(255), nullable=False),
        sa.Column("model", sa.String(255), nullable=False),
        sa.Column("source", sa.String(255), nullable=False),
        sa.Column("requests", sa.Integer, nullable=False),
        sa.Column("input_tokens", sa.BigInteger, nullable=False),
        sa.Column("output_tokens", sa.BigInteger, nullable=False),
        sa.Column("estimated", sa.Integer, nullable=False),
        sa.Column("update_time", sa.DateTime, nullable=False),
        sa.UniqueConstraint(
            "user_id", "day", "scope", "model", "source", name="inference_usage_user_id_day_scope_model_source_key"
        ),
    )


def downgrade() -> None:
    drop_table("inference_usage")
