"""Add privacy-safe call signals for the Loss Map.

Revision ID: 20261214_0044
Revises: 20260921_0041
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "20261214_0044"
down_revision = "20260921_0041"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "call_quality_analyses",
        sa.Column("loss_map_signals", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("call_quality_analyses", "loss_map_signals")
