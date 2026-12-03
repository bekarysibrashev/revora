"""Store reports sent by the clinic call analyst."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '20261203_0043'
down_revision = '20260928_0042'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'clinic_call_reports',
        sa.Column('tenant_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('tenants.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('local_id', sa.String(64), primary_key=True),
        sa.Column('payload', postgresql.JSONB(), nullable=False),
        sa.Column('source_updated_at', sa.String(64), nullable=False),
        sa.Column('received_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.execute('ALTER TABLE clinic_call_reports ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE clinic_call_reports FORCE ROW LEVEL SECURITY')
    op.execute("CREATE POLICY tenant_isolation ON clinic_call_reports USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid) WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)")


def downgrade():
    op.drop_table('clinic_call_reports')
