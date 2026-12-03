"""Storage for ИАЗ — the on-premise call transcription agent.

The agent runs on a computer inside the clinic. It has no public address, so
Revora never connects to it: the agent polls Revora instead. These tables hold
the work queue, the agent's liveness signal and the per-clinic access tokens.
"""
from datetime import datetime
from uuid import UUID

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, Numeric, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, TenantScopedMixin, TimestampMixin, UUIDPrimaryKeyMixin


class ClinicCallReport(Base):
    __tablename__ = 'clinic_call_reports'
    tenant_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey('tenants.id', ondelete='CASCADE'), primary_key=True)
    local_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    source_updated_at: Mapped[str] = mapped_column(String(64), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class IazAgentToken(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One shared secret per clinic, stored only as a SHA-256 hash.

    Deliberately NOT row-level-security protected: the agent presents a secret
    before any tenant is known, so this lookup has to happen outside tenant
    context. The table holds hashes only — never a transcript or a phone number.
    """

    __tablename__ = "iaz_agent_tokens"

    tenant_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(150))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id")
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class IazJob(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """One call waiting to be transcribed, or already transcribed.

    Status flow:
        queued -> claimed -> done
                          -> failed (retries exhausted)
        claimed -> queued (agent went away; requeued by timeout)

    ``transcript`` is cleared once the analysis pipeline has consumed it, so raw
    conversation text is not kept longer than it is needed.
    """

    __tablename__ = "iaz_jobs"

    tenant_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), index=True
    )
    call_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("calls.id", ondelete="CASCADE"), index=True
    )
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    recording_url: Mapped[str | None] = mapped_column(Text)

    # Transcript as returned by the agent: {"text": str, "segments": [...]}.
    # Segments carry start_ms/end_ms so the analyst can attribute speakers.
    transcript: Mapped[dict | None] = mapped_column(JSONB)
    transcript_received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    transcript_cleared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    claimed_by: Mapped[str | None] = mapped_column(String(200))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error_code: Mapped[str | None] = mapped_column(String(100))
    error_message: Mapped[str | None] = mapped_column(String(500))

    engine: Mapped[str | None] = mapped_column(String(50))
    engine_version: Mapped[str | None] = mapped_column(String(20))
    processing_seconds: Mapped[float | None] = mapped_column(Numeric(10, 2))
    audio_seconds: Mapped[float | None] = mapped_column(Numeric(10, 2))


class IazAgent(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    """Liveness of one clinic computer.

    The whole point of this table is that a switched-off clinic PC becomes
    visible in the interface instead of silently swallowing the call queue.
    """

    __tablename__ = "iaz_agents"

    tenant_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), index=True
    )
    hostname: Mapped[str] = mapped_column(String(200), index=True)
    version: Mapped[str | None] = mapped_column(String(20))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    jobs_done: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(String(500))
