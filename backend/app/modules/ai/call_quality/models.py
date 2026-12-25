"""Persistent, versioned rules and results for call quality control."""
from uuid import UUID

from datetime import datetime
from decimal import Decimal
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, TenantScopedMixin, TimestampMixin, UUIDPrimaryKeyMixin


class CallWorkerHeartbeat(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Durable liveness marker for the embedded call-quality worker."""

    __tablename__ = "call_worker_heartbeats"
    __table_args__ = (UniqueConstraint("worker_name"),)

    worker_name: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    state: Mapped[str] = mapped_column(String(30), nullable=False, default="running")
    last_heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    last_error: Mapped[str | None] = mapped_column(String(500))


class CallQualityRuleSet(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    __tablename__ = "call_quality_rule_sets"
    __table_args__ = (UniqueConstraint("tenant_id", "version"),)

    tenant_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(150))
    success_definition: Mapped[str] = mapped_column(Text)
    partial_success_definition: Mapped[str] = mapped_column(Text)
    loss_definition: Mapped[str] = mapped_column(Text)
    criteria: Mapped[list[dict]] = mapped_column(JSONB)
    loss_reasons: Mapped[list[str]] = mapped_column(JSONB)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_by_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"))


class CallQualityAnalysis(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    __tablename__ = "call_quality_analyses"
    __table_args__ = (UniqueConstraint("tenant_id", "call_id"),)

    tenant_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    call_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("calls.id", ondelete="CASCADE"), index=True)
    rule_set_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("call_quality_rule_sets.id", ondelete="RESTRICT"))
    status: Mapped[str] = mapped_column(String(30), default="pending", index=True)
    result: Mapped[str | None] = mapped_column(String(30), index=True)
    # NULL означает «оценка не поставлена, и есть причина» — не ноль и не
    # «ещё считается». Причина лежит в score_reason, а признак того, что
    # разбор вообще имел право на оценку, — в roles_resolved.
    score: Mapped[int | None] = mapped_column(Integer)
    score_reason: Mapped[str | None] = mapped_column(Text)
    # Отдельная колонка, а не вывод из score: по ней фильтруется
    # отчётность. Разборы без ролей нельзя складывать в средние по
    # сотрудникам, и это должно быть видно в запросе, а не угадываться.
    roles_resolved: Mapped[bool | None] = mapped_column(Boolean, index=True)
    # Версия конвейера. До v2 оценка ставилась всегда, даже когда роли
    # были неизвестны, поэтому старые и новые разборы несравнимы.
    engine_version: Mapped[str | None] = mapped_column(String(20), index=True)
    summary: Mapped[str | None] = mapped_column(Text)
    criteria_scores: Mapped[list[dict] | None] = mapped_column(JSONB)
    loss_reasons: Mapped[list[str] | None] = mapped_column(JSONB)
    recommendations: Mapped[list[str] | None] = mapped_column(JSONB)
    strengths: Mapped[list[str] | None] = mapped_column(JSONB)
    flags: Mapped[dict | None] = mapped_column(JSONB)
    evidence: Mapped[list[dict] | None] = mapped_column(JSONB)
    # Privacy-safe structured facts consumed by the Loss Map. Transcripts and
    # medical details are never persisted here.
    loss_map_signals: Mapped[dict | None] = mapped_column(JSONB)
    languages: Mapped[list[str] | None] = mapped_column(JSONB)
    mixed_language: Mapped[bool | None] = mapped_column(Boolean)
    operator_speaker: Mapped[str | None] = mapped_column(String(30))
    customer_speaker: Mapped[str | None] = mapped_column(String(30))
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(4, 3))
    needs_review: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    error_code: Mapped[str | None] = mapped_column(String(100))
    error_message: Mapped[str | None] = mapped_column(String(500))
    queued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    processing_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    model_version: Mapped[str | None] = mapped_column(String(100))
