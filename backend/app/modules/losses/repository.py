from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from hashlib import sha256
from typing import Callable, Iterable, TypeVar
from uuid import UUID

from sqlalchemy import and_, case, exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.modules.ai.call_quality.models import CallQualityAnalysis
from app.modules.doctors.models import Doctor
from app.modules.finance.models import RevenueFact
from app.modules.losses.models import LossOpportunity
from app.modules.reports.repository import OfficialReportsRepository
from app.modules.sales.models import Appointment, Call, Lead, Patient, ServiceDirection
from app.modules.sales.repository import reconcile_lost_leads
from app.modules.tenancy.models import Branch
from app.modules.whatsapp.models import WhatsAppConversation, WhatsAppMessage

ZERO = Decimal("0")
Row = TypeVar("Row")
# The queue is intentionally limited to work that still needs a person.  A
# confirmed re-booking, recovery or rejection remains available in the audit
# trail and summary, but must not occupy a card in the operational map.
ACTIONABLE_LOSS_STATUSES = ("open", "in_progress")
# A transferred/cancelled/no-show slot is not a replacement booking by itself.
# Only an actual active or completed later appointment resolves the episode.
FOLLOWUP_APPOINTMENT_STATUSES = ("scheduled", "completed")


def unresolved_appointment_conditions(tenant_id: UUID, start: datetime, end: datetime):
    """Find cancellations/no-shows without a later live visit for that patient.

    Follow-up lookup is intentionally not limited to the selected reporting
    period or branch; it is restricted to the same tenant and patient.
    """
    later = aliased(Appointment)
    return (
        Appointment.tenant_id == tenant_id,
        Appointment.patient_id.is_not(None),
        Appointment.status.in_(["no_show", "cancelled"]),
        Appointment.starts_at >= start,
        Appointment.starts_at < end,
        ~exists(select(later.id).where(
            later.tenant_id == Appointment.tenant_id,
            later.patient_id == Appointment.patient_id,
            later.id != Appointment.id,
            later.starts_at > Appointment.starts_at,
            later.status.in_(FOLLOWUP_APPOINTMENT_STATUSES),
        )),
    )


def latest_event_per_episode(
    rows: Iterable[Row],
    *,
    episode_key: Callable[[Row], object],
    occurred_at: Callable[[Row], datetime],
) -> list[Row]:
    """Keep one latest unresolved event per person or phone.

    A cancellation is an event, not a new lost patient. This prevents a person
    with multiple cancelled slots from inflating the work queue.
    """
    latest: dict[object, Row] = {}
    for row in rows:
        key = episode_key(row)
        previous = latest.get(key)
        if previous is None or occurred_at(row) > occurred_at(previous):
            latest[key] = row
    return list(latest.values())


def _bounded_rate(
    numerator: Decimal | int,
    denominator: Decimal | int,
    *,
    default: Decimal,
    minimum: Decimal,
    maximum: Decimal,
) -> Decimal:
    """Return a stable observed funnel rate without trusting tiny samples."""
    denominator_value = Decimal(denominator)
    if denominator_value < Decimal("20"):
        return default
    observed = Decimal(numerator) / denominator_value
    return min(maximum, max(minimum, observed))


def expected_contact_value(
    *,
    average_visit: Decimal,
    leads_total: int,
    leads_won: int,
    appointments_total: int,
    appointments_completed: int,
    revenue_accrual: Decimal,
    revenue_payment: Decimal,
) -> tuple[Decimal, dict[str, float]]:
    """Probability-weight one inbound contact instead of calling its full LTV lost."""
    booking_rate = _bounded_rate(
        leads_won,
        leads_total,
        default=Decimal("0.35"),
        minimum=Decimal("0.10"),
        maximum=Decimal("0.80"),
    )
    show_rate = _bounded_rate(
        appointments_completed,
        appointments_total,
        default=Decimal("0.75"),
        minimum=Decimal("0.30"),
        maximum=Decimal("0.98"),
    )
    collection_rate = (
        min(Decimal("1"), max(Decimal("0.30"), revenue_payment / revenue_accrual))
        if revenue_accrual > ZERO
        else Decimal("0.85")
    )
    amount = average_visit * booking_rate * show_rate * collection_rate
    return amount.quantize(Decimal("0.01")), {
        "booking_rate": float(booking_rate),
        "show_rate": float(show_rate),
        "collection_rate": float(collection_rate),
    }


@dataclass(frozen=True)
class LossCandidate:
    fingerprint: str
    branch_id: UUID | None
    loss_type: str
    severity: str
    title: str
    description: str
    recommended_action: str
    entity_type: str | None
    entity_id: UUID | None
    estimated_amount: Decimal
    confidence: Decimal
    evidence: dict[str, object]
    assigned_user_id: UUID | None = None


@dataclass(frozen=True)
class LossTotals:
    estimated_total: Decimal
    recovered_total: Decimal
    open_count: int
    in_progress_count: int
    booked_count: int
    recovered_count: int
    critical_count: int
    total_count: int
    stage_counts: dict[str, int]
    stage_amounts: dict[str, Decimal]


class LossRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def detect(
        self,
        tenant_id: UUID,
        date_from: date,
        date_to: date,
        branch_id: UUID | None,
    ) -> list[LossCandidate]:
        # See sales/repository.py::reconcile_lost_leads -- this is the other
        # real reader of Lead.status == "lost" (lost_leads_query below), and
        # without this call it would always see zero rows: nothing else on
        # this code path ever persists that status.
        await reconcile_lost_leads(self.session, tenant_id)
        start = self._start(date_from)
        end = self._end(date_to)

        completed_query = select(func.count(Appointment.id)).where(
            Appointment.tenant_id == tenant_id,
            Appointment.status == "completed",
            Appointment.starts_at >= start,
            Appointment.starts_at < end,
        )
        accrual_query = select(func.coalesce(func.sum(RevenueFact.amount), 0)).where(
            RevenueFact.tenant_id == tenant_id,
            RevenueFact.recognition_type == "accrual",
            RevenueFact.occurred_at >= start,
            RevenueFact.occurred_at < end,
        )
        if branch_id:
            completed_query = completed_query.where(Appointment.branch_id == branch_id)
            accrual_query = accrual_query.where(RevenueFact.branch_id == branch_id)
        completed = int((await self.session.scalar(completed_query)) or 0)
        accrual = Decimal((await self.session.scalar(accrual_query)) or 0)
        official_values, _, _ = await OfficialReportsRepository(self.session).exact_values(
            tenant_id,
            date_from,
            date_to,
            {
                "appointments_total",
                "appointments_completed",
                "revenue_accrual",
                "revenue_payment",
            },
            [branch_id] if branch_id else None,
        )
        # The production 1C extension sends audited report totals even when
        # canonical per-patient revenue rows are unavailable. Use that same
        # source as the dashboards so the loss map never values hundreds of
        # real cancellations at zero merely because the detailed fallback is
        # incomplete.
        completed = int(official_values.get("appointments_completed", completed))
        accrual = official_values.get("revenue_accrual", accrual)
        average_visit = accrual / completed if completed else ZERO

        appointment_total_query = select(func.count(Appointment.id)).where(
            Appointment.tenant_id == tenant_id,
            Appointment.status != "deleted",
            Appointment.starts_at >= start,
            Appointment.starts_at < end,
        )
        lead_funnel_query = select(
            func.count(Lead.id),
            func.sum(case((Lead.status.in_(["won", "converted"]), 1), else_=0)),
        ).where(
            Lead.tenant_id == tenant_id,
            Lead.created_at >= start,
            Lead.created_at < end,
        )
        payment_query = select(func.coalesce(func.sum(RevenueFact.amount), 0)).where(
            RevenueFact.tenant_id == tenant_id,
            RevenueFact.recognition_type == "payment",
            RevenueFact.occurred_at >= start,
            RevenueFact.occurred_at < end,
        )
        if branch_id:
            appointment_total_query = appointment_total_query.where(
                Appointment.branch_id == branch_id
            )
            lead_funnel_query = lead_funnel_query.where(Lead.branch_id == branch_id)
            payment_query = payment_query.where(RevenueFact.branch_id == branch_id)
        if "appointments_total" in official_values:
            appointment_total = int(official_values["appointments_total"])
        else:
            appointment_total = int(
                (await self.session.scalar(appointment_total_query)) or 0
            )
        lead_total, won_count = (await self.session.execute(lead_funnel_query)).one()
        lead_total = int(lead_total or 0)
        won_count = int(won_count or 0)
        if "revenue_payment" in official_values:
            payments = official_values["revenue_payment"]
        else:
            payments = Decimal((await self.session.scalar(payment_query)) or 0)
        contact_value, contact_rates = expected_contact_value(
            average_visit=average_visit,
            leads_total=lead_total,
            leads_won=won_count,
            appointments_total=appointment_total,
            appointments_completed=completed,
            revenue_accrual=accrual,
            revenue_payment=payments,
        )

        # Revenue and appointment dimensions are distinct SQL columns; build
        # the maps explicitly so the grouping always references the
        # table being queried.
        async def dimension_averages(appointment_dimension, revenue_dimension):
            counts = select(appointment_dimension, func.count(Appointment.id)).where(
                Appointment.tenant_id == tenant_id,
                Appointment.status == "completed",
                Appointment.starts_at >= start,
                Appointment.starts_at < end,
                appointment_dimension.is_not(None),
            )
            payments = select(revenue_dimension, func.coalesce(func.sum(RevenueFact.amount), 0)).where(
                RevenueFact.tenant_id == tenant_id,
                RevenueFact.recognition_type == "payment",
                RevenueFact.occurred_at >= start,
                RevenueFact.occurred_at < end,
                revenue_dimension.is_not(None),
            )
            if branch_id:
                counts = counts.where(Appointment.branch_id == branch_id)
                payments = payments.where(RevenueFact.branch_id == branch_id)
            count_map = dict((await self.session.execute(counts.group_by(appointment_dimension))).all())
            payment_map = dict((await self.session.execute(payments.group_by(revenue_dimension))).all())
            return {
                key: Decimal(payment_map.get(key) or 0) / count
                for key, count in count_map.items()
                if count and Decimal(payment_map.get(key) or 0) > ZERO
            }

        patient_averages = await dimension_averages(
            Appointment.patient_id, RevenueFact.patient_id
        )
        doctor_averages = await dimension_averages(Appointment.doctor_id, RevenueFact.doctor_id)
        direction_averages = await dimension_averages(
            Appointment.direction_id, RevenueFact.direction_id
        )

        appointment_query = select(
            Appointment.id,
            Appointment.branch_id,
            Appointment.status,
            Appointment.starts_at,
            Appointment.patient_id,
            Appointment.doctor_id,
            Appointment.direction_id,
            Appointment.is_primary,
            Patient.external_id.label("patient_external_id"),
            Patient.last_visit_at,
            Patient.visit_count,
            Doctor.full_name.label("doctor_name"),
            ServiceDirection.name.label("direction_name"),
            Branch.name.label("branch_name"),
        ).join(
            Patient,
            (Patient.tenant_id == Appointment.tenant_id)
            & (Patient.id == Appointment.patient_id),
        ).outerjoin(
            Doctor,
            (Doctor.tenant_id == Appointment.tenant_id)
            & (Doctor.id == Appointment.doctor_id),
        ).outerjoin(
            ServiceDirection,
            (ServiceDirection.tenant_id == Appointment.tenant_id)
            & (ServiceDirection.id == Appointment.direction_id),
        ).outerjoin(
            Branch,
            (Branch.tenant_id == Appointment.tenant_id)
            & (Branch.id == Appointment.branch_id),
        ).where(
            # A stable 1C patient link is essential for reliable matching. A
            # missing phone does not mean that the patient was not at risk.
            *unresolved_appointment_conditions(tenant_id, start, end),
        )
        if branch_id:
            appointment_query = appointment_query.where(Appointment.branch_id == branch_id)
        appointment_rows = (await self.session.execute(appointment_query)).all()
        appointments = latest_event_per_episode(
            appointment_rows,
            episode_key=lambda row: row.patient_id,
            occurred_at=lambda row: row.starts_at,
        )

        candidates: list[LossCandidate] = []
        for row in appointments:
            is_no_show = row.status == "no_show"
            has_patient_value = row.patient_id in patient_averages
            if row.patient_id in patient_averages:
                unit_value, basis, basis_confidence = (
                    patient_averages[row.patient_id], "patient_payment_average", Decimal("0.9000")
                )
            elif row.direction_id in direction_averages:
                unit_value, basis, basis_confidence = (
                    direction_averages[row.direction_id], "direction_payment_average", Decimal("0.8000")
                )
            elif row.doctor_id in doctor_averages:
                unit_value, basis, basis_confidence = (
                    doctor_averages[row.doctor_id], "doctor_payment_average", Decimal("0.7000")
                )
            else:
                unit_value, basis, basis_confidence = (
                    average_visit, "clinic_accrual_average", Decimal("0.5000")
                )
            confidence = basis_confidence if has_patient_value else Decimal("0.30")
            estimate = (
                unit_value if is_no_show else unit_value * Decimal("0.60")
            ) if has_patient_value else ZERO
            candidates.append(
                LossCandidate(
                    fingerprint=self._fingerprint(f"appointment_episode:{row.patient_id}"),
                    branch_id=row.branch_id,
                    loss_type=row.status,
                    severity="critical" if is_no_show else "warning",
                    title="Неявка пациента" if is_no_show else "Отменённый приём",
                    description=(
                        "Зарезервированное время врача осталось без завершённого приёма."
                        if is_no_show
                        else "Запись была отменена и требует проверки повторного бронирования."
                    ),
                    recommended_action=(
                        "Связаться с пациентом и предложить два конкретных свободных времени."
                        if is_no_show
                        else "Проверить историю и дату последней синхронизации 1С; если пациент не записан повторно — связаться."
                    ),
                    entity_type="appointment",
                    entity_id=row.id,
                    estimated_amount=estimate.quantize(Decimal("0.01")),
                    confidence=confidence,
                    evidence={
                        "episode_kind": "patient",
                        "appointment_status": row.status,
                        "starts_at": row.starts_at.isoformat(),
                        "appointment_is_primary": row.is_primary,
                        "patient_external_id": row.patient_external_id,
                        "branch_name": row.branch_name,
                        "doctor_name": row.doctor_name,
                        "direction_name": row.direction_name,
                        "patient_visit_count": row.visit_count,
                        "patient_last_visit_at": row.last_visit_at.isoformat() if row.last_visit_at is not None else None,
                        "doctor_linked": row.doctor_id is not None,
                        "direction_linked": row.direction_id is not None,
                        "estimation_basis": basis,
                        "unit_value": float(unit_value) if has_patient_value else None,
                        "financial_estimate_proven": has_patient_value,
                        "funnel_stage": "visit",
                        "reason_code": row.status,
                        "proof": "no_later_active_appointment_in_imported_data",
                        # The current 1C contract does not send a structured
                        # cancellation reason. Never invent one from a call.
                        "cancellation_reason_available": False,
                    },
                )
            )

        lost_leads_query = select(Lead.id, Lead.branch_id, Lead.source, Lead.created_at).where(
            Lead.tenant_id == tenant_id,
            Lead.status == "lost",
            Lead.patient_id.is_(None),
            Lead.created_at >= start,
            Lead.created_at < end,
            # A missed inbound call already has a more precise response-stage
            # case. Showing both cards would double-count one person.
            ~exists(
                select(Call.id).where(
                    Call.tenant_id == Lead.tenant_id,
                    Call.lead_id == Lead.id,
                )
            ),
        )
        if branch_id:
            lost_leads_query = lost_leads_query.where(Lead.branch_id == branch_id)
        for row in (await self.session.execute(lost_leads_query)).all():
            estimate = contact_value
            estimate = max(ZERO, estimate)
            candidates.append(
                LossCandidate(
                    fingerprint=self._fingerprint(f"lost_lead:{row.id}"),
                    branch_id=row.branch_id,
                    loss_type="lost_lead",
                    severity="warning",
                    title="Обращение не дошло до записи",
                    description="После последнего контакта прошло 14 дней: пациента и записи в 1С нет.",
                    recommended_action="Проверить причину потери и выполнить один контрольный контакт.",
                    entity_type="lead",
                    entity_id=row.id,
                    estimated_amount=estimate.quantize(Decimal("0.01")),
                    confidence=Decimal("0.4500"),
                    evidence={
                        "source": row.source,
                        "created_at": row.created_at.isoformat(),
                        "estimation_basis": "probability_weighted_funnel",
                        "unit_value": float(average_visit),
                        "funnel_stage": "booking",
                        "reason_code": "no_patient_or_appointment_after_14_days",
                        "proof": "lead_stale_and_patient_unlinked",
                        **contact_rates,
                    },
                )
            )

        callback = aliased(Call)
        callback_patient = aliased(Patient)
        callback_appointment = aliased(Appointment)
        missed_calls = select(
            Call.id,
            Call.branch_id,
            Call.phone_hash,
            Call.started_at,
            Call.duration_seconds,
            Lead.assigned_user_id,
        ).outerjoin(
            Lead,
            (Lead.tenant_id == Call.tenant_id) & (Lead.id == Call.lead_id),
        ).where(
            Call.tenant_id == tenant_id,
            Call.phone_hash.is_not(None),
            func.lower(Call.direction).in_(["in", "incoming", "inbound", "входящий"]),
            # Kcell history reports Missed/Success explicitly; duration includes ringing.
            func.lower(func.trim(Call.outcome)).in_(["missed", "no_answer", "no answer", "noanswer", "not answered"]),
            Call.started_at >= start,
            Call.started_at < end,
            Call.started_at < datetime.now(UTC) - timedelta(minutes=30),
            ~exists(
                select(callback.id).where(
                    callback.tenant_id == Call.tenant_id,
                    callback.phone_hash == Call.phone_hash,
                    callback.id != Call.id,
                    func.lower(callback.direction).in_(
                        ["out", "outgoing", "outbound", "исходящий"]
                    ),
                    callback.started_at > Call.started_at,
                    func.lower(func.trim(callback.outcome)).in_(["success", "answered", "connected"]),
                )
            ),
            ~exists(
                select(callback_appointment.id)
                .join(
                    callback_patient,
                    (callback_patient.tenant_id == callback_appointment.tenant_id)
                    & (callback_patient.id == callback_appointment.patient_id),
                )
                .where(
                    callback_appointment.tenant_id == Call.tenant_id,
                    callback_patient.phone_hash == Call.phone_hash,
                    callback_appointment.starts_at >= Call.started_at,
                    callback_appointment.status.in_(["scheduled", "completed", "transferred"]),
                )
            ),
        )
        if branch_id:
            missed_calls = missed_calls.where(Call.branch_id == branch_id)
        missed_call_rows = (await self.session.execute(missed_calls)).all()
        for row in latest_event_per_episode(
            missed_call_rows,
            episode_key=lambda row: row.phone_hash,
            occurred_at=lambda row: row.started_at,
        ):
            estimate = contact_value
            estimate = max(ZERO, estimate)
            candidates.append(
                LossCandidate(
                    fingerprint=self._fingerprint(f"missed_call_episode:{row.phone_hash}"),
                    branch_id=row.branch_id,
                    loss_type="missed_call",
                    severity="critical",
                    title="Пропущенный входящий звонок",
                    description="Входящий звонок не перешёл в разговор с клиникой.",
                    recommended_action="Перезвонить и зафиксировать результат обращения.",
                    entity_type="call",
                    entity_id=row.id,
                    estimated_amount=estimate,
                    confidence=Decimal("0.5000"),
                    evidence={
                        "episode_kind": "phone",
                        "started_at": row.started_at.isoformat(),
                        "duration_seconds": row.duration_seconds or 0,
                        "response_sla_minutes": 30,
                        "estimation_basis": "probability_weighted_funnel",
                        "unit_value": float(average_visit),
                        "funnel_stage": "response",
                        "reason_code": "missed_without_callback",
                        "proof": "no_later_outbound_call_or_appointment",
                        **contact_rates,
                    },
                    assigned_user_id=row.assigned_user_id,
                )
            )

        inbound = aliased(WhatsAppMessage)
        later_outbound = aliased(WhatsAppMessage)
        booked_patient = aliased(Patient)
        booked_appointment = aliased(Appointment)
        unanswered = select(
            inbound.id,
            inbound.conversation_id,
            inbound.provider_timestamp,
            WhatsAppConversation.assigned_user_id,
        ).join(
            WhatsAppConversation,
            (WhatsAppConversation.tenant_id == inbound.tenant_id)
            & (WhatsAppConversation.id == inbound.conversation_id),
        ).where(
            inbound.tenant_id == tenant_id,
            inbound.direction == "in",
            inbound.provider_timestamp >= start,
            inbound.provider_timestamp < end,
            inbound.provider_timestamp < datetime.now(UTC) - timedelta(minutes=30),
            ~exists(
                select(later_outbound.id).where(
                    later_outbound.tenant_id == inbound.tenant_id,
                    later_outbound.conversation_id == inbound.conversation_id,
                    later_outbound.direction == "out",
                    later_outbound.provider_timestamp > inbound.provider_timestamp,
                )
            ),
            ~exists(
                select(booked_appointment.id)
                .join(
                    booked_patient,
                    (booked_patient.tenant_id == booked_appointment.tenant_id)
                    & (booked_patient.id == booked_appointment.patient_id),
                )
                .where(
                    booked_appointment.tenant_id == inbound.tenant_id,
                    booked_patient.phone_hash == WhatsAppConversation.contact_hash,
                    booked_appointment.starts_at >= inbound.provider_timestamp,
                    booked_appointment.status.in_(["scheduled", "completed", "transferred"]),
                )
            ),
        ).distinct(inbound.conversation_id).order_by(
            inbound.conversation_id, inbound.provider_timestamp.desc()
        )
        if branch_id:
            # WhatsApp conversations do not carry a proven branch. Never
            # guess one or expose an unscoped item in a branch-only view.
            unanswered = unanswered.where(False)
        for row in (await self.session.execute(unanswered)).all():
            estimate = contact_value
            estimate = max(ZERO, estimate)
            candidates.append(
                LossCandidate(
                    fingerprint=self._fingerprint(
                        f"whatsapp_unanswered:{row.conversation_id}"
                    ),
                    branch_id=None,
                    loss_type="whatsapp_unanswered",
                    severity="warning",
                    title="WhatsApp без ответа",
                    description="Сообщение пациента осталось без исходящего ответа более 30 минут.",
                    recommended_action="Ответить пациенту и предложить запись.",
                    entity_type="whatsapp_message",
                    entity_id=row.id,
                    estimated_amount=estimate,
                    confidence=Decimal("0.4000"),
                    evidence={
                        "occurred_at": row.provider_timestamp.isoformat(),
                        "response_sla_minutes": 30,
                        "estimation_basis": "probability_weighted_funnel",
                        "unit_value": float(average_visit),
                        "funnel_stage": "response",
                        "reason_code": "whatsapp_unanswered_after_sla",
                        "proof": "no_reply_and_no_appointment",
                        **contact_rates,
                    },
                    assigned_user_id=row.assigned_user_id,
                )
            )

        # Accrual minus cash received is a receivables/finance signal, not
        # proof that a client was lost. It belongs to P&L and cash-flow views,
        # therefore the client loss map intentionally excludes it.
        return candidates

    async def upsert(
        self,
        tenant_id: UUID,
        candidates: list[LossCandidate],
        date_from: date,
        date_to: date,
    ) -> int:
        await self._reopen_cancelled_followups(tenant_id, candidates)
        now = datetime.now(UTC)
        values = [
            {
                "tenant_id": tenant_id,
                "branch_id": item.branch_id,
                "assigned_user_id": item.assigned_user_id,
                "fingerprint": item.fingerprint,
                "loss_type": item.loss_type,
                "severity": item.severity,
                "status": "open",
                "title": item.title,
                "description": item.description,
                "recommended_action": item.recommended_action,
                "entity_type": item.entity_type,
                "entity_id": item.entity_id,
                "estimated_amount": item.estimated_amount,
                "recovered_amount": ZERO,
                "currency": "KZT",
                "confidence": item.confidence,
                "evidence": item.evidence,
                "period_start": date_from,
                "period_end": date_to,
                "detected_at": now,
                "last_detected_at": now,
            }
            for item in candidates
        ]
        # A three-month clinic range can yield thousands of cancellations.
        # Sending one INSERT per opportunity made the HTTP refresh take minutes
        # on Render. Keep batches below PostgreSQL's parameter limit while
        # reducing the operation to a handful of round trips.
        for offset in range(0, len(values), 500):
            statement = insert(LossOpportunity).values(values[offset : offset + 500])
            # A new cancellation after an earlier rebooking is a new risk.
            # Only reopen automatically booked cases for a strictly newer
            # event; never reopen a manual dismissal or confirmed recovery.
            newer_booked_cancellation = and_(
                LossOpportunity.status == "booked",
                LossOpportunity.entity_type == "appointment",
                statement.excluded.entity_type == "appointment",
                statement.excluded.evidence["starts_at"].astext
                > LossOpportunity.evidence["starts_at"].astext,
            )
            can_update_event = or_(
                LossOpportunity.status.in_(ACTIONABLE_LOSS_STATUSES),
                newer_booked_cancellation,
            )
            statement = statement.on_conflict_do_update(
                index_elements=["tenant_id", "fingerprint"],
                set_={
                    "branch_id": statement.excluded.branch_id,
                    # A patient can cancel more than once. Keep the source
                    # event and its evidence in sync for actionable cases.
                    "entity_id": case(
                        (can_update_event, statement.excluded.entity_id),
                        else_=LossOpportunity.entity_id,
                    ),
                    "loss_type": case(
                        (can_update_event, statement.excluded.loss_type),
                        else_=LossOpportunity.loss_type,
                    ),
                    "assigned_user_id": func.coalesce(
                        LossOpportunity.assigned_user_id, statement.excluded.assigned_user_id
                    ),
                    "severity": statement.excluded.severity,
                    "title": statement.excluded.title,
                    "description": statement.excluded.description,
                    "recommended_action": statement.excluded.recommended_action,
                    "estimated_amount": statement.excluded.estimated_amount,
                    "confidence": statement.excluded.confidence,
                    "status": case((newer_booked_cancellation, "open"), else_=LossOpportunity.status),
                    "resolved_at": case((newer_booked_cancellation, None), else_=LossOpportunity.resolved_at),
                    "evidence": case((can_update_event, statement.excluded.evidence), else_=LossOpportunity.evidence),
                    "period_start": statement.excluded.period_start,
                    "period_end": statement.excluded.period_end,
                    "last_detected_at": statement.excluded.last_detected_at,
                },
            )
            await self.session.execute(statement)
        return len(candidates)

    async def _reopen_cancelled_followups(
        self, tenant_id: UUID, candidates: list[LossCandidate]
    ) -> None:
        """Reopen only auto-booked cases whose known follow-up was cancelled.

        The follow-up can fall outside the selected display period. A missing
        follow-up is not enough evidence: we require the same patient and the
        exact previously saved appointment time in a cancelled state.
        """
        fingerprints = [c.fingerprint for c in candidates if c.entity_type == "appointment"]
        if not fingerprints:
            return
        prior = (await self.session.execute(
            select(LossOpportunity.id, LossOpportunity.evidence, Appointment.patient_id)
            .join(Appointment, and_(
                Appointment.id == LossOpportunity.entity_id,
                Appointment.tenant_id == LossOpportunity.tenant_id,
            ))
            .where(
                LossOpportunity.tenant_id == tenant_id,
                LossOpportunity.fingerprint.in_(fingerprints),
                LossOpportunity.status == "booked",
                LossOpportunity.entity_type == "appointment",
            )
        )).all()
        eligible = []
        for row in prior:
            evidence = row.evidence or {}
            if evidence.get("recovery_basis") != "later_patient_appointment" or not row.patient_id:
                continue
            try:
                booked_at = datetime.fromisoformat(str(evidence.get("booked_at")))
            except ValueError:
                continue
            if booked_at.tzinfo is None:
                continue
            eligible.append((row.id, row.patient_id, booked_at))
        if not eligible:
            return
        patient_ids = {patient for _, patient, _ in eligible}
        cancelled = (await self.session.execute(
            select(Appointment.patient_id, Appointment.starts_at).where(
                Appointment.tenant_id == tenant_id,
                Appointment.patient_id.in_(patient_ids),
                Appointment.status.in_(["cancelled", "no_show", "deleted"]),
            )
        )).all()
        cancelled_slots = {(row.patient_id, row.starts_at) for row in cancelled}
        reopen_ids = [case_id for case_id, patient_id, booked_at in eligible
                      if (patient_id, booked_at) in cancelled_slots]
        if reopen_ids:
            await self.session.execute(
                update(LossOpportunity).where(
                    LossOpportunity.tenant_id == tenant_id,
                    LossOpportunity.id.in_(reopen_ids),
                    LossOpportunity.status == "booked",
                ).values(status="open", resolved_at=None)
            )

    async def dismiss_absent(
        self,
        tenant_id: UUID,
        candidates: list[LossCandidate],
        date_from: date,
        date_to: date,
        branch_id: UUID | None = None,
    ) -> int:
        """Close false positives that no longer satisfy loss evidence.

        A recalculation may discover that an appointment was rescheduled, a
        missed call received a callback, or WhatsApp received a reply. Only
        untouched open cards are closed automatically; assigned work remains
        in progress until a person or a confirmed payment resolves it.
        """
        fingerprints = [candidate.fingerprint for candidate in candidates]
        statement = update(LossOpportunity).where(
            LossOpportunity.tenant_id == tenant_id,
            LossOpportunity.period_start == date_from,
            LossOpportunity.period_end == date_to,
            LossOpportunity.status == "open",
        )
        if branch_id is not None:
            statement = statement.where(LossOpportunity.branch_id == branch_id)
        if fingerprints:
            statement = statement.where(~LossOpportunity.fingerprint.in_(fingerprints))
        result = await self.session.execute(
            statement.values(status="dismissed", resolved_at=datetime.now(UTC))
        )
        return result.rowcount or 0

    async def list(
        self,
        tenant_id: UUID,
        date_from: date,
        date_to: date,
        branch_id: UUID | None,
    ) -> list[LossOpportunity]:
        statement = (
            select(LossOpportunity)
            .where(
                LossOpportunity.tenant_id == tenant_id,
                LossOpportunity.period_start == date_from,
                LossOpportunity.period_end == date_to,
                LossOpportunity.status.in_(ACTIONABLE_LOSS_STATUSES),
            )
            .order_by(
                case((LossOpportunity.status == "open", 0), else_=1),
                LossOpportunity.estimated_amount.desc(),
            )
            .limit(500)
        )
        if branch_id:
            statement = statement.where(LossOpportunity.branch_id == branch_id)
        return list((await self.session.scalars(statement)).all())

    async def contact_phone_ciphertexts(
        self, tenant_id: UUID, opportunities: Iterable[LossOpportunity]
    ) -> dict[UUID, str]:
        """Return encrypted phones for cases that have a proven patient link.

        The number is projected for the authorised loss-map UI only. It is not
        copied into loss evidence, audit records, notifications or exports.
        """
        records = list(opportunities)
        result: dict[UUID, str] = {}
        appointment_ids = [
            item.entity_id
            for item in records
            if item.entity_type == "appointment" and item.entity_id is not None
        ]
        if appointment_ids:
            rows = await self.session.execute(
                select(LossOpportunity.id, Patient.phone_e164_encrypted)
                .join(Appointment, Appointment.id == LossOpportunity.entity_id)
                .join(Patient, Patient.id == Appointment.patient_id)
                .where(
                    LossOpportunity.tenant_id == tenant_id,
                    LossOpportunity.id.in_([item.id for item in records]),
                    Appointment.id.in_(appointment_ids),
                    Patient.phone_e164_encrypted.is_not(None),
                )
            )
            result.update({row.id: row.phone_e164_encrypted for row in rows.all()})

        lead_ids = [
            item.entity_id
            for item in records
            if item.entity_type == "lead" and item.entity_id is not None
        ]
        if lead_ids:
            rows = await self.session.execute(
                select(LossOpportunity.id, Patient.phone_e164_encrypted)
                .join(Lead, Lead.id == LossOpportunity.entity_id)
                .join(Patient, Patient.id == Lead.patient_id)
                .where(
                    LossOpportunity.tenant_id == tenant_id,
                    LossOpportunity.id.in_([item.id for item in records]),
                    Lead.id.in_(lead_ids),
                    Patient.phone_e164_encrypted.is_not(None),
                )
            )
            result.update({row.id: row.phone_e164_encrypted for row in rows.all()})

        call_ids = [
            item.entity_id
            for item in records
            if item.entity_type == "call" and item.entity_id is not None
        ]
        if call_ids:
            rows = await self.session.execute(
                select(LossOpportunity.id, Patient.phone_e164_encrypted)
                .join(Call, Call.id == LossOpportunity.entity_id)
                .join(
                    Patient,
                    (Patient.tenant_id == Call.tenant_id)
                    & (Patient.phone_hash == Call.phone_hash),
                )
                .where(
                    LossOpportunity.tenant_id == tenant_id,
                    LossOpportunity.id.in_([item.id for item in records]),
                    Call.id.in_(call_ids),
                    Patient.phone_e164_encrypted.is_not(None),
                )
            )
            result.update({row.id: row.phone_e164_encrypted for row in rows.all()})
        return result

    async def call_recovery_signals(
        self, tenant_id: UUID, opportunities: Iterable[LossOpportunity]
    ) -> dict[UUID, dict[str, object]]:
        """Aggregate privacy-safe telephony facts for appointment losses.

        Matching is performed by tenant and the patient's phone hash. Only
        calls after the cancelled/no-show appointment are considered recovery
        activity. No transcript, open phone number or medical data is read.
        """
        records = [
            item
            for item in opportunities
            if item.entity_type == "appointment" and item.entity_id is not None
        ]
        if not records:
            return {}

        statement = (
            select(
                LossOpportunity.id.label("opportunity_id"),
                Call.started_at,
                Call.duration_seconds,
                Call.outcome,
                CallQualityAnalysis.result.label("analysis_result"),
                CallQualityAnalysis.loss_map_signals,
            )
            .join(Appointment, Appointment.id == LossOpportunity.entity_id)
            .join(Patient, Patient.id == Appointment.patient_id)
            .join(
                Call,
                (Call.tenant_id == Patient.tenant_id)
                & (Call.phone_hash == Patient.phone_hash)
                # A no-show cannot be recovered by a call made before the
                # missed visit. A cancellation can be followed up immediately.
                & (Call.started_at >= case(
                    (LossOpportunity.loss_type == "no_show", Appointment.starts_at),
                    else_=Appointment.updated_at,
                )),
            )
            .outerjoin(
                CallQualityAnalysis,
                (CallQualityAnalysis.tenant_id == Call.tenant_id)
                & (CallQualityAnalysis.call_id == Call.id),
            )
            .where(
                LossOpportunity.tenant_id == tenant_id,
                LossOpportunity.id.in_([item.id for item in records]),
                Patient.phone_hash.is_not(None),
            )
            .order_by(LossOpportunity.id, Call.started_at)
        )
        rows = (await self.session.execute(statement)).all()
        result: dict[UUID, dict[str, object]] = {}
        for row in rows:
            summary = result.setdefault(
                row.opportunity_id,
                {
                    "attempts": 0,
                    "connected": False,
                    "last_call_at": None,
                    "last_outcome": None,
                    "analysis_result": None,
                    "signals": None,
                },
            )
            summary["attempts"] = int(summary["attempts"]) + 1
            summary["last_call_at"] = row.started_at
            summary["last_outcome"] = row.outcome
            if row.analysis_result is not None:
                summary["analysis_result"] = row.analysis_result
            signals = None
            if isinstance(row.loss_map_signals, dict):
                from pydantic import ValidationError
                from app.modules.ai.call_quality.intelligence import LossMapSignals
                try:
                    signals = LossMapSignals.model_validate(row.loss_map_signals).model_dump()
                except ValidationError:
                    pass
            if signals:
                summary["signals"] = signals
            if signals and signals.get("contact_outcome") == "connected":
                summary["connected"] = True
        return result

    async def summary(
        self,
        tenant_id: UUID,
        date_from: date,
        date_to: date,
        branch_id: UUID | None,
    ) -> LossTotals:
        """Aggregate the whole map, independently from the 500-card UI page."""
        active_amount = case(
            (
                ~LossOpportunity.status.in_(["booked", "recovered", "dismissed"]),
                LossOpportunity.estimated_amount,
            ),
            else_=ZERO,
        )
        statement = select(
            func.coalesce(func.sum(active_amount), ZERO),
            func.coalesce(func.sum(LossOpportunity.recovered_amount), ZERO),
            func.sum(case((LossOpportunity.status == "open", 1), else_=0)),
            func.sum(case((LossOpportunity.status == "in_progress", 1), else_=0)),
            func.sum(case((LossOpportunity.status == "booked", 1), else_=0)),
            func.sum(case((LossOpportunity.status == "recovered", 1), else_=0)),
            func.sum(
                case(
                    (
                        (LossOpportunity.severity == "critical")
                        & (LossOpportunity.status == "open"),
                        1,
                    ),
                    else_=0,
                )
            ),
            # `total` drives the UI's "build/recalculate" state.  It must
            # mean the same thing as the cards the manager sees: actionable
            # cases only, not a historical mix of booked and dismissed rows.
            func.sum(
                case(
                    (LossOpportunity.status.in_(ACTIONABLE_LOSS_STATUSES), 1),
                    else_=0,
                )
            ),
        ).where(
            LossOpportunity.tenant_id == tenant_id,
            LossOpportunity.period_start == date_from,
            LossOpportunity.period_end == date_to,
        )
        if branch_id:
            statement = statement.where(LossOpportunity.branch_id == branch_id)
        row = (await self.session.execute(statement)).one()
        stage = LossOpportunity.evidence["funnel_stage"].astext
        stage_statement = (
            select(
                stage,
                func.count(LossOpportunity.id),
                func.coalesce(func.sum(LossOpportunity.estimated_amount), ZERO),
            )
            .where(
                LossOpportunity.tenant_id == tenant_id,
                LossOpportunity.period_start == date_from,
                LossOpportunity.period_end == date_to,
                ~LossOpportunity.status.in_(["booked", "recovered", "dismissed"]),
            )
            .group_by(stage)
        )
        if branch_id:
            stage_statement = stage_statement.where(
                LossOpportunity.branch_id == branch_id
            )
        stage_rows = (await self.session.execute(stage_statement)).all()
        return LossTotals(
            estimated_total=Decimal(row[0] or 0),
            recovered_total=Decimal(row[1] or 0),
            open_count=int(row[2] or 0),
            in_progress_count=int(row[3] or 0),
            booked_count=int(row[4] or 0),
            recovered_count=int(row[5] or 0),
            critical_count=int(row[6] or 0),
            total_count=int(row[7] or 0),
            stage_counts={str(item[0]): int(item[1]) for item in stage_rows if item[0]},
            stage_amounts={
                str(item[0]): Decimal(item[2] or 0) for item in stage_rows if item[0]
            },
        )

    async def reconcile_recoveries(
        self,
        tenant_id: UUID,
        date_from: date,
        date_to: date,
        branch_id: UUID | None,
    ) -> int:
        """Resolve a case when the same patient later books or pays.

        A booking is a successful return, but not proof of revenue; it has its
        own state. Payment confirms recovery. Neither outcome relies on a
        Telegram click or a staff assertion.
        """
        opportunities = select(LossOpportunity).where(
            LossOpportunity.tenant_id == tenant_id,
            LossOpportunity.period_start == date_from,
            LossOpportunity.period_end == date_to,
            LossOpportunity.status.in_(["open", "in_progress"]),
            LossOpportunity.entity_type.in_(["appointment", "lead", "call", "whatsapp_message"]),
        )
        if branch_id:
            opportunities = opportunities.where(LossOpportunity.branch_id == branch_id)
        items = list((await self.session.scalars(opportunities)).all())
        if not items:
            return 0

        event_by_opportunity: dict[UUID, tuple[UUID | None, datetime | None]] = {}

        appointment_ids = [item.entity_id for item in items if item.entity_type == "appointment"]
        if appointment_ids:
            rows = await self.session.execute(
                select(Appointment.id, Appointment.patient_id, Appointment.starts_at).where(
                    Appointment.tenant_id == tenant_id,
                    Appointment.id.in_(appointment_ids),
                )
            )
            entity_map = {row.id: (row.patient_id, row.starts_at) for row in rows.all()}
            event_by_opportunity.update(
                (item.id, entity_map.get(item.entity_id, (None, None)))
                for item in items
                if item.entity_type == "appointment"
            )

        lead_ids = [item.entity_id for item in items if item.entity_type == "lead"]
        if lead_ids:
            rows = await self.session.execute(
                select(Lead.id, Lead.patient_id, Lead.created_at).where(
                    Lead.tenant_id == tenant_id, Lead.id.in_(lead_ids)
                )
            )
            entity_map = {row.id: (row.patient_id, row.created_at) for row in rows.all()}
            event_by_opportunity.update(
                (item.id, entity_map.get(item.entity_id, (None, None)))
                for item in items
                if item.entity_type == "lead"
            )

        call_ids = [item.entity_id for item in items if item.entity_type == "call"]
        if call_ids:
            rows = await self.session.execute(
                select(Call.id, Lead.patient_id, Call.started_at)
                .outerjoin(
                    Lead,
                    (Lead.tenant_id == Call.tenant_id) & (Lead.id == Call.lead_id),
                )
                .where(Call.tenant_id == tenant_id, Call.id.in_(call_ids))
            )
            entity_map = {row.id: (row.patient_id, row.started_at) for row in rows.all()}
            event_by_opportunity.update(
                (item.id, entity_map.get(item.entity_id, (None, None)))
                for item in items
                if item.entity_type == "call"
            )

        message_ids = [
            item.entity_id for item in items if item.entity_type == "whatsapp_message"
        ]
        if message_ids:
            rows = (
                await self.session.execute(
                    select(
                        WhatsAppMessage.id,
                        WhatsAppMessage.provider_timestamp,
                        WhatsAppMessage.created_at,
                        WhatsAppConversation.contact_hash,
                    )
                    .join(
                        WhatsAppConversation,
                        (WhatsAppConversation.tenant_id == WhatsAppMessage.tenant_id)
                        & (WhatsAppConversation.id == WhatsAppMessage.conversation_id),
                    )
                    .where(
                        WhatsAppMessage.tenant_id == tenant_id,
                        WhatsAppMessage.id.in_(message_ids),
                    )
                )
            ).all()
            hashes = {row.contact_hash for row in rows}
            lead_rows = await self.session.execute(
                select(Lead.external_id, Lead.patient_id).where(
                    Lead.tenant_id == tenant_id, Lead.external_id.in_(hashes)
                )
            )
            patient_by_hash = {row.external_id: row.patient_id for row in lead_rows.all()}
            entity_map = {
                row.id: (
                    patient_by_hash.get(row.contact_hash),
                    row.provider_timestamp or row.created_at,
                )
                for row in rows
            }
            event_by_opportunity.update(
                (item.id, entity_map.get(item.entity_id, (None, None)))
                for item in items
                if item.entity_type == "whatsapp_message"
            )

        patient_ids = {
            patient_id
            for patient_id, event_at in event_by_opportunity.values()
            if patient_id is not None and event_at is not None
        }
        appointments_by_patient: dict[UUID, list[datetime]] = {}
        payments_by_patient: dict[UUID, list[tuple[datetime, Decimal]]] = {}
        if patient_ids:
            appointment_rows = await self.session.execute(
                select(Appointment.patient_id, Appointment.starts_at).where(
                    Appointment.tenant_id == tenant_id,
                    Appointment.patient_id.in_(patient_ids),
                    Appointment.status.in_(FOLLOWUP_APPOINTMENT_STATUSES),
                )
            )
            for row in appointment_rows.all():
                appointments_by_patient.setdefault(row.patient_id, []).append(row.starts_at)
            payment_rows = await self.session.execute(
                select(
                    RevenueFact.patient_id,
                    RevenueFact.occurred_at,
                    RevenueFact.amount,
                ).where(
                    RevenueFact.tenant_id == tenant_id,
                    RevenueFact.patient_id.in_(patient_ids),
                    RevenueFact.recognition_type == "payment",
                )
            )
            for row in payment_rows.all():
                payments_by_patient.setdefault(row.patient_id, []).append(
                    (row.occurred_at, Decimal(row.amount))
                )

        recovered = 0
        for item in items:
            patient_id, event_at = event_by_opportunity.get(item.id, (None, None))
            if patient_id is None or event_at is None:
                continue
            booked_at = next(
                (
                    occurred_at
                    for occurred_at in appointments_by_patient.get(patient_id, [])
                    if occurred_at > event_at
                ),
                None,
            )
            if booked_at is not None:
                item.status = "booked"
                item.resolved_at = datetime.now(UTC)
                item.evidence = {
                    **item.evidence,
                    "recovery_basis": "later_patient_appointment",
                    "booked_at": booked_at.isoformat(),
                    "recovery_confirmed_at": item.resolved_at.isoformat(),
                }
                recovered += 1
                continue
            # A payment may relate to an earlier treatment; it is not proof
            # that a cancelled appointment was rebooked.
            if item.entity_type == "appointment":
                continue
            payment = sum(
                (
                    amount
                    for occurred_at, amount in payments_by_patient.get(patient_id, [])
                    if occurred_at >= event_at
                ),
                ZERO,
            )
            if payment <= ZERO:
                continue
            item.status = "recovered"
            item.recovered_amount = payment.quantize(Decimal("0.01"))
            item.resolved_at = datetime.now(UTC)
            item.evidence = {
                **item.evidence,
                "recovery_basis": "later_patient_payment",
                "recovery_confirmed_at": item.resolved_at.isoformat(),
            }
            recovered += 1
        return recovered

    async def get(self, tenant_id: UUID, opportunity_id: UUID) -> LossOpportunity | None:
        return await self.session.scalar(
            select(LossOpportunity).where(
                LossOpportunity.tenant_id == tenant_id,
                LossOpportunity.id == opportunity_id,
            )
        )

    @staticmethod
    def _fingerprint(value: str) -> str:
        return sha256(value.encode("utf-8")).hexdigest()

    @staticmethod
    def _start(value: date) -> datetime:
        return datetime.combine(value, time.min, tzinfo=UTC)

    @staticmethod
    def _end(value: date) -> datetime:
        return datetime.combine(value + timedelta(days=1), time.min, tzinfo=UTC)
