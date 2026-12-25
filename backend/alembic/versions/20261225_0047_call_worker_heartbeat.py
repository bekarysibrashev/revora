"""Persist embedded call worker liveness.

Revision ID: 20261225_0047
Revises: 20261221_0046
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20261225_0047"
down_revision = "20261221_0046"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "call_worker_heartbeats",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("worker_name", sa.String(length=100), nullable=False),
        sa.Column("state", sa.String(length=30), nullable=False),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_error", sa.String(length=500)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("worker_name"),
    )
    op.create_index("ix_call_worker_heartbeats_worker_name", "call_worker_heartbeats", ["worker_name"])
    op.create_index("ix_call_worker_heartbeats_last_heartbeat_at", "call_worker_heartbeats", ["last_heartbeat_at"])


def downgrade() -> None:
    op.drop_table("call_worker_heartbeats")
