"""Durable department jobs, budget reservations and schedules."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = "20261211_0044"
down_revision = "20261203_0043"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("department_agent_runs",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", pg.UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("actor_id", pg.UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("agent", sa.String(30), nullable=False),
        sa.Column("request_key", sa.String(120), nullable=False),
        sa.Column("date_from", sa.Date(), nullable=False),
        sa.Column("date_to", sa.Date(), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("report", pg.JSONB(), nullable=False),
        sa.Column("sources", pg.JSONB(), nullable=False),
        sa.Column("task_ids", pg.JSONB(), nullable=False),
        sa.Column("error_code", sa.String(100)),
        sa.Column("model", sa.String(100)),
        sa.Column("reserved_kzt", sa.Integer(), nullable=False),
        sa.Column("budget_month", sa.String(7)),
        sa.Column("input_tokens", sa.Integer()),
        sa.Column("output_tokens", sa.Integer()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("tenant_id", "request_key"),
        sa.CheckConstraint("reserved_kzt >= 0", name="reservation_positive"),
    )
    op.create_index("ix_department_agent_runs_tenant_id", "department_agent_runs", ["tenant_id"])
    op.create_index("ix_department_agent_runs_status", "department_agent_runs", ["status"])
    op.create_index("ix_department_agent_runs_budget_month", "department_agent_runs", ["budget_month"])
    op.create_table("department_agent_schedules",
        sa.Column("tenant_id", pg.UUID(as_uuid=True), sa.ForeignKey("tenants.id"), primary_key=True),
        sa.Column("actor_id", pg.UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("interval_hours", sa.Integer(), nullable=False),
        sa.Column("next_run_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("interval_hours >= 24", name="interval_minimum"),
    )
    for table in ("department_agent_runs", "department_agent_schedules"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"""CREATE POLICY tenant_isolation ON {table}
            USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
            WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)""")


def downgrade():
    op.drop_table("department_agent_schedules")
    op.drop_table("department_agent_runs")
