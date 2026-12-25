"""Operational recovery queue built from canonical loss cases and channel events."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy import DateTime, ForeignKey, String, Text, UniqueConstraint, or_, select
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, TenantScopedMixin, TimestampMixin, UUIDPrimaryKeyMixin
from app.core.errors import AppError
from app.core.config import get_settings
from app.core.data_protection import SensitiveDataProtectionError, decrypt_sensitive_text
from app.core.security import phone_hash_candidates
from app.modules.auth.models import User, UserBranch, UserRole
from app.modules.losses.models import LossOpportunity
from app.modules.sales.models import Appointment, Call, Lead, Patient
from app.modules.whatsapp.models import WhatsAppConversation, WhatsAppMessage
from app.modules.whatsapp.security import WhatsAppDataProtectionError, decrypt_contact
from app.modules.losses.repository import LossRepository


class SalesTask(UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin, Base):
    __tablename__ = "sales_tasks"
    __table_args__ = (UniqueConstraint("tenant_id", "opportunity_id"),)

    tenant_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    opportunity_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("loss_opportunities.id", ondelete="CASCADE"), index=True)
    assigned_user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    next_action: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    contact_channel: Mapped[str | None] = mapped_column(String(24))
    contact_result: Mapped[str | None] = mapped_column(String(80))
    last_contact_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_event_id: Mapped[str | None] = mapped_column(String(100))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TaskItem(BaseModel):
    id: UUID
    opportunity_id: UUID
    lead_id: UUID | None = None
    campaign_external_id: str | None = None
    source_at: datetime | None = None
    title: str
    loss_type: str
    priority: str
    branch_id: UUID | None
    assigned_user_id: UUID | None
    due_at: datetime
    next_action: str
    status: str
    contact_channel: str | None
    contact_result: str | None
    last_contact_at: datetime | None
    phone_masked: str | None = None
    phone_e164: str | None = None
    whatsapp_conversation_id: UUID | None = None
    patient_reply: str | None = None


class TaskList(BaseModel):
    items: list[TaskItem]
    overdue: int
    due_today: int


class TaskAssignee(BaseModel):
    id: UUID
    name: str


async def task_assignees(session: AsyncSession, user: User) -> list[TaskAssignee]:
    _allowed(user)
    statement = select(User).where(User.tenant_id == user.tenant_id,
        User.role == UserRole.SALES_MANAGER, User.is_active.is_(True))
    allowed = {link.branch_id for link in user.branch_links}
    if user.role in {UserRole.ADMINISTRATOR, UserRole.SALES_MANAGER} or allowed:
        statement = statement.join(UserBranch, UserBranch.user_id == User.id).where(UserBranch.branch_id.in_(allowed))
    users = (await session.scalars(statement.distinct().order_by(User.full_name))).all()
    return [TaskAssignee(id=item.id, name=item.full_name) for item in users]


class TaskUpdate(BaseModel):
    assigned_user_id: UUID | None = None
    due_at: datetime | None = None
    next_action: str | None = Field(default=None, min_length=1, max_length=1000)


def _allowed(user: User, branch_id: UUID | None = None) -> None:
    if user.role not in {UserRole.OWNER, UserRole.MANAGER, UserRole.ADMINISTRATOR, UserRole.SALES_MANAGER}:
        raise AppError("FORBIDDEN", "Sales tasks are unavailable for this role", 403)
    allowed = {link.branch_id for link in user.branch_links}
    if user.role in {UserRole.ADMINISTRATOR, UserRole.SALES_MANAGER} and branch_id is not None and branch_id not in allowed:
        raise AppError("BRANCH_FORBIDDEN", "Task is outside your branch scope", 403)
    if branch_id and allowed and branch_id not in allowed:
        raise AppError("BRANCH_FORBIDDEN", "Task is outside your branch scope", 403)


async def list_tasks(session: AsyncSession, user: User) -> TaskList:
    _allowed(user)
    now = datetime.now(UTC)
    periods_query = select(LossOpportunity.period_start, LossOpportunity.period_end).where(
        LossOpportunity.tenant_id == user.tenant_id,
        LossOpportunity.status.in_(("open", "in_progress")),
    ).distinct()
    periods = (await session.execute(periods_query)).all()
    repository = LossRepository(session)
    scoped_branches = {link.branch_id for link in user.branch_links}
    for period_start, period_end in periods:
        if user.role in {UserRole.ADMINISTRATOR, UserRole.SALES_MANAGER}:
            for scoped_branch in scoped_branches:
                await repository.reconcile_recoveries(user.tenant_id, period_start, period_end, scoped_branch)
        else:
            await repository.reconcile_recoveries(user.tenant_id, period_start, period_end, None)
    await session.flush()
    cases_query = select(LossOpportunity).where(
        LossOpportunity.tenant_id == user.tenant_id,
        or_(LossOpportunity.status.in_(("open", "in_progress")),
            LossOpportunity.id.in_(select(SalesTask.opportunity_id).where(SalesTask.tenant_id == user.tenant_id))),
    ).order_by(LossOpportunity.detected_at.desc())
    cases = list((await session.scalars(cases_query)).all())
    allowed = {link.branch_id for link in user.branch_links}
    if user.role in {UserRole.ADMINISTRATOR, UserRole.SALES_MANAGER}:
        cases = [case for case in cases if case.branch_id in allowed]
    elif allowed:
        cases = [case for case in cases if case.branch_id in allowed]
    if not cases:
        return TaskList(items=[], overdue=0, due_today=0)
    ids = [case.id for case in cases]
    tasks = {task.opportunity_id: task for task in (await session.scalars(select(SalesTask).where(
        SalesTask.tenant_id == user.tenant_id, SalesTask.opportunity_id.in_(ids)
    ))).all()}
    appointment_ids = [case.entity_id for case in cases if case.entity_type == "appointment" and case.entity_id]
    lead_ids = [case.entity_id for case in cases if case.entity_type == "lead" and case.entity_id]
    call_ids = [case.entity_id for case in cases if case.entity_type == "call" and case.entity_id]
    whatsapp_ids = [case.entity_id for case in cases if case.entity_type == "whatsapp_message" and case.entity_id]
    patients = {}
    patient_phones: dict[UUID, str] = {}
    lead_by_id: dict[UUID, Lead] = {}
    source_hashes: dict[UUID, str] = {}
    source_calls: dict[UUID, Call] = {}
    source_messages: dict[UUID, WhatsAppMessage] = {}
    source_conversations: dict[UUID, WhatsAppConversation] = {}
    phone_variants: dict[str, set[str]] = {}
    thresholds = {}
    if appointment_ids:
        rows = (await session.execute(select(Appointment.id, Appointment.starts_at, Appointment.updated_at,
            Patient.phone_hash, Patient.phone_e164_encrypted).join(
            Patient, Patient.id == Appointment.patient_id
        ).where(Appointment.tenant_id == user.tenant_id, Appointment.id.in_(appointment_ids)))).all()
        patients = {row.id: row.phone_hash for row in rows if row.phone_hash}
        thresholds = {row.id: (row.starts_at, row.updated_at) for row in rows}
        key = get_settings().patient_data_key.get_secret_value()
        for row in rows:
            if row.phone_e164_encrypted and key:
                try:
                    phone = decrypt_sensitive_text(row.phone_e164_encrypted, key, setting_name="PATIENT_DATA_KEY")
                    patient_phones[row.id] = phone
                    if row.phone_hash:
                        phone_variants[row.phone_hash] = phone_hash_candidates(phone)
                except (SensitiveDataProtectionError, ValueError):
                    pass
    if lead_ids:
        for lead in (await session.scalars(select(Lead).where(
            Lead.tenant_id == user.tenant_id, Lead.id.in_(lead_ids)
        ))).all():
            lead_by_id[lead.id] = lead
            source_hashes[lead.id] = lead.external_id
            thresholds[lead.id] = (lead.last_contact_at, lead.last_contact_at)
    if call_ids:
        for source in (await session.scalars(select(Call).where(
            Call.tenant_id == user.tenant_id, Call.id.in_(call_ids)
        ))).all():
            source_calls[source.id] = source
            source_hashes[source.id] = source.phone_hash
            thresholds[source.id] = (source.started_at, source.started_at)
    if whatsapp_ids:
        for source in (await session.scalars(select(WhatsAppMessage).where(
            WhatsAppMessage.tenant_id == user.tenant_id, WhatsAppMessage.id.in_(whatsapp_ids)
        ))).all():
            source_messages[source.id] = source
            thresholds[source.id] = (source.provider_timestamp or source.created_at, source.provider_timestamp or source.created_at)
        conversation_ids = [source.conversation_id for source in source_messages.values()]
        if conversation_ids:
            for conversation in (await session.scalars(select(WhatsAppConversation).where(
                WhatsAppConversation.tenant_id == user.tenant_id,
                WhatsAppConversation.id.in_(conversation_ids)
            ))).all():
                source_conversations[conversation.id] = conversation
            for source in source_messages.values():
                conversation = source_conversations.get(source.conversation_id)
                if conversation:
                    source_hashes[source.id] = conversation.contact_hash
    hashes = set(patients.values())
    hashes.update(source_hashes.values())
    for variants in phone_variants.values():
        hashes.update(variants)
    canonical_by_hash = {candidate: canonical for canonical, variants in phone_variants.items() for candidate in variants}
    canonical_by_hash.update({canonical: canonical for canonical in patients.values()})
    lead_by_hash: dict[str, Lead] = {}
    if hashes:
        for lead in (await session.scalars(select(Lead).where(
            Lead.tenant_id == user.tenant_id, Lead.external_id.in_(hashes)
        ))).all():
            lead_by_id[lead.id] = lead
            lead_by_hash[canonical_by_hash.get(lead.external_id, lead.external_id)] = lead
    calls: dict[str, Call] = {}
    conversations: dict[str, WhatsAppConversation] = {}
    messages: dict[UUID, WhatsAppMessage] = {}
    replies: dict[UUID, WhatsAppMessage] = {}
    if hashes:
        for call in (await session.scalars(select(Call).where(
            Call.tenant_id == user.tenant_id, Call.phone_hash.in_(hashes)
        ).order_by(Call.started_at.desc()).limit(2000))).all():
            calls.setdefault(canonical_by_hash.get(call.phone_hash, call.phone_hash), call)
        for conversation in (await session.scalars(select(WhatsAppConversation).where(
            WhatsAppConversation.tenant_id == user.tenant_id,
            WhatsAppConversation.contact_hash.in_(hashes)
        ).order_by(WhatsAppConversation.last_message_at.desc()))).all():
            conversations.setdefault(canonical_by_hash.get(conversation.contact_hash, conversation.contact_hash), conversation)
        if conversations:
            for message in (await session.scalars(select(WhatsAppMessage).where(
                WhatsAppMessage.tenant_id == user.tenant_id,
                WhatsAppMessage.conversation_id.in_([item.id for item in conversations.values()]),
                WhatsAppMessage.is_draft.is_(False),
            ).order_by(WhatsAppMessage.created_at.desc()).limit(2000))).all():
                messages.setdefault(message.conversation_id, message)
                if message.direction == "in":
                    replies.setdefault(message.conversation_id, message)
    output = []
    for case in cases:
        task = tasks.get(case.id)
        if task is None:
            if case.status not in {"open", "in_progress"}:
                continue
            task = SalesTask(tenant_id=user.tenant_id, opportunity_id=case.id,
                assigned_user_id=case.assigned_user_id, due_at=now + timedelta(hours=2),
                next_action=case.recommended_action, status="pending")
            session.add(task)
            await session.flush()
        if case.status in {"booked", "recovered", "dismissed"}:
            task.status = case.status
            task.closed_at = task.closed_at or now
        phone_hash = patients.get(case.entity_id) or source_hashes.get(case.entity_id)
        lead = lead_by_id.get(case.entity_id) if case.entity_type == "lead" else lead_by_hash.get(phone_hash)
        call = calls.get(phone_hash) if phone_hash else None
        conversation = conversations.get(phone_hash) if phone_hash else None
        if case.entity_type == "whatsapp_message" and case.entity_id in source_messages:
            conversation = source_conversations.get(source_messages[case.entity_id].conversation_id) or conversation
        message = messages.get(conversation.id) if conversation else None
        reply = replies.get(conversation.id) if conversation else None
        events = []
        source_time = thresholds.get(case.entity_id, (case.detected_at, case.detected_at))[0]
        threshold = source_time if case.entity_type in {"call", "whatsapp_message"} or case.loss_type == "no_show" else case.detected_at
        if call and call.started_at >= threshold and call.id != case.entity_id:
            events.append((call.started_at, "call", call.outcome or ("connected" if (call.duration_seconds or 0) > 0 else "unknown"), str(call.id)))
        if message:
            timestamp = message.provider_timestamp or message.created_at
            if timestamp >= threshold and message.id != case.entity_id:
                result = "patient_replied" if message.direction == "in" else message.status
                events.append((timestamp, "whatsapp", result, str(message.id)))
        if events:
            event_at, channel, result, event_id = max(events, key=lambda event: event[0])
            if event_id != task.last_event_id:
                task.last_contact_at, task.contact_channel, task.contact_result, task.last_event_id = event_at, channel, result, event_id
                if task.status == "pending":
                    task.status = "contacted"
                    task.due_at = event_at + timedelta(days=1)
                    task.next_action = "Проверить ответ пациента и согласовать повторную запись"
                if result == "patient_replied":
                    task.due_at = min(task.due_at, now)
                    task.next_action = "Ответить пациенту и согласовать повторную запись"
        reply_text = None
        if reply and reply.body_ciphertext and (reply.provider_timestamp or reply.created_at) >= threshold:
            secret = get_settings().whatsapp_data_key.get_secret_value()
            if secret:
                try:
                    reply_text = decrypt_contact(reply.body_ciphertext, secret)[:300]
                except WhatsAppDataProtectionError:
                    pass
        output.append(TaskItem(id=task.id, opportunity_id=case.id,
            lead_id=lead.id if lead else None,
            campaign_external_id=(lead.attribution_data or {}).get("campaign_id") if lead and lead.source == "meta" else None,
            source_at=thresholds.get(case.entity_id, (case.detected_at,))[0],
            title=case.title,
            loss_type=case.loss_type, priority=case.severity, branch_id=case.branch_id,
            assigned_user_id=task.assigned_user_id, due_at=task.due_at,
            next_action=task.next_action, status=task.status,
            contact_channel=task.contact_channel, contact_result=task.contact_result,
            last_contact_at=task.last_contact_at,
            phone_masked=(call.phone_masked if call else None) or (source_calls[case.entity_id].phone_masked if case.entity_id in source_calls else None) or (conversation.contact_masked if conversation else None),
            phone_e164=patient_phones.get(case.entity_id),
            whatsapp_conversation_id=conversation.id if conversation else None,
            patient_reply=reply_text))
    output.sort(key=lambda item: (item.status in {"booked", "recovered", "dismissed"}, item.priority != "critical", item.due_at))
    active = [item for item in output if item.status not in {"booked", "recovered", "dismissed"}]
    return TaskList(items=output, overdue=sum(item.due_at < now for item in active),
        due_today=sum(item.due_at.date() == now.date() for item in active))


async def update_task(session: AsyncSession, user: User, task_id: UUID, payload: TaskUpdate) -> TaskItem:
    task = await session.scalar(select(SalesTask).where(SalesTask.id == task_id, SalesTask.tenant_id == user.tenant_id))
    if task is None:
        raise AppError("TASK_NOT_FOUND", "Sales task not found", 404)
    case = await session.scalar(select(LossOpportunity).where(LossOpportunity.id == task.opportunity_id,
        LossOpportunity.tenant_id == user.tenant_id))
    if case is None:
        raise AppError("TASK_NOT_FOUND", "Sales task not found", 404)
    _allowed(user, case.branch_id)
    if task.status in {"booked", "recovered", "dismissed"}:
        raise AppError("TASK_CLOSED", "Closed task cannot be changed", 409)
    if payload.assigned_user_id:
        assignee = await session.scalar(select(User).where(User.id == payload.assigned_user_id,
            User.tenant_id == user.tenant_id, User.is_active.is_(True)))
        if assignee is None or assignee.role != UserRole.SALES_MANAGER:
            raise AppError("INVALID_ASSIGNEE", "Select an active sales employee", 422)
        branch_link = await session.scalar(select(UserBranch).where(
            UserBranch.user_id == assignee.id, UserBranch.branch_id == case.branch_id))
        if branch_link is None:
            raise AppError("INVALID_ASSIGNEE", "Employee is outside the task branch", 422)
        task.assigned_user_id = assignee.id
    if payload.due_at:
        task.due_at = payload.due_at
    if payload.next_action:
        task.next_action = payload.next_action
    await session.flush()
    # Commit before rebuilding the response so a subsequent GET (or page
    # reload) observes the exact value written by this PATCH.  The request
    # dependency commits again harmlessly, while this explicit boundary keeps
    # the operational queue read-after-write safe for callers that refresh
    # immediately after saving.
    await session.commit()
    return next(item for item in (await list_tasks(session, user)).items if item.id == task_id)
