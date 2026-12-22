"""Store one operational sales task per loss opportunity.

Revision ID: 20261221_0046
Revises: 20261217_0045
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from alembic import op

revision = "20261221_0046"
down_revision = "20261217_0045"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sales_tasks",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("opportunity_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("loss_opportunities.id", ondelete="CASCADE"), nullable=False),
        sa.Column("assigned_user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("next_action", sa.Text(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("contact_channel", sa.String(24)),
        sa.Column("contact_result", sa.String(80)),
        sa.Column("last_contact_at", sa.DateTime(timezone=True)),
        sa.Column("last_event_id", sa.String(100)),
        sa.Column("closed_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("tenant_id", "opportunity_id"),
    )
    for name in ("tenant_id", "opportunity_id", "due_at", "status"):
        op.create_index(f"ix_sales_tasks_{name}", "sales_tasks", [name])


def downgrade() -> None:
    op.drop_table("sales_tasks")
