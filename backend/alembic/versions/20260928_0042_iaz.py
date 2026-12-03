"""ИАЗ: on-premise call transcription agent

Revision ID: 20260928_0042
Revises: 20260911_0040
Create Date: 2026-09-28
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20260928_0042"
down_revision: str | None = "20260911_0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _tenant_policy(table: str) -> None:
    op.execute(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY')
    op.execute(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY')
    op.execute(
        f'''CREATE POLICY tenant_isolation ON "{table}"
            USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
            WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)'''
    )


def upgrade() -> None:
    # Access tokens for the clinic computers.
    #
    # Deliberately WITHOUT a row-level-security policy: the agent presents its
    # secret before any tenant is known, so this lookup cannot itself be
    # tenant-scoped. The table stores SHA-256 hashes only — no conversation
    # content and no personal data.
    op.create_table(
        "iaz_agent_tokens",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(150), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("last_used_at", sa.DateTime(timezone=True)),
        sa.Column("created_by_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id")),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_iaz_agent_tokens_tenant_id", "iaz_agent_tokens", ["tenant_id"])
    op.create_index("ix_iaz_agent_tokens_token_hash", "iaz_agent_tokens",
                    ["token_hash"], unique=True)
    op.create_index("ix_iaz_agent_tokens_is_active", "iaz_agent_tokens", ["is_active"])

    # The work queue.
    op.create_table(
        "iaz_jobs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("call_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("calls.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="queued"),
        sa.Column("recording_url", sa.Text()),
        sa.Column("transcript", postgresql.JSONB()),
        sa.Column("transcript_received_at", sa.DateTime(timezone=True)),
        sa.Column("transcript_cleared_at", sa.DateTime(timezone=True)),
        sa.Column("claimed_at", sa.DateTime(timezone=True)),
        sa.Column("claimed_by", sa.String(200)),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_code", sa.String(100)),
        sa.Column("error_message", sa.String(500)),
        sa.Column("engine", sa.String(50)),
        sa.Column("engine_version", sa.String(20)),
        sa.Column("processing_seconds", sa.Numeric(10, 2)),
        sa.Column("audio_seconds", sa.Numeric(10, 2)),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        # One job per call: the queue is rebuilt lazily on every claim, and this
        # is what stops a call from being queued twice.
        sa.UniqueConstraint("tenant_id", "call_id", name="uq_iaz_jobs_tenant_call"),
    )
    op.create_index("ix_iaz_jobs_tenant_id", "iaz_jobs", ["tenant_id"])
    op.create_index("ix_iaz_jobs_call_id", "iaz_jobs", ["call_id"])
    op.create_index("ix_iaz_jobs_status", "iaz_jobs", ["status"])
    op.create_index("ix_iaz_jobs_claimed_at", "iaz_jobs", ["claimed_at"])
    # The claim query asks for the oldest queued job of one clinic.
    op.create_index("ix_iaz_jobs_queue", "iaz_jobs", ["tenant_id", "status", "created_at"])
    _tenant_policy("iaz_jobs")

    # Liveness of the clinic computers.
    op.create_table(
        "iaz_agents",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("hostname", sa.String(200), nullable=False),
        sa.Column("version", sa.String(20)),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("jobs_done", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.String(500)),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("tenant_id", "hostname", name="uq_iaz_agents_tenant_hostname"),
    )
    op.create_index("ix_iaz_agents_tenant_id", "iaz_agents", ["tenant_id"])
    op.create_index("ix_iaz_agents_hostname", "iaz_agents", ["hostname"])
    op.create_index("ix_iaz_agents_last_seen_at", "iaz_agents", ["last_seen_at"])
    _tenant_policy("iaz_agents")


def downgrade() -> None:
    op.execute('DROP POLICY IF EXISTS tenant_isolation ON "iaz_agents"')
    op.drop_table("iaz_agents")
    op.execute('DROP POLICY IF EXISTS tenant_isolation ON "iaz_jobs"')
    op.drop_table("iaz_jobs")
    op.drop_table("iaz_agent_tokens")
