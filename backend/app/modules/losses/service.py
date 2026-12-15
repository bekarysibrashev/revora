from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from app.core.config import Settings, get_settings
from app.core.data_protection import SensitiveDataProtectionError, decrypt_sensitive_text
from app.core.errors import AppError
from app.modules.auth.models import User, UserRole
from app.modules.losses.repository import LossRepository
from app.modules.losses.schemas import (
    LossMapResponse,
    LossMapSummary,
    LossOpportunityResponse,
    LossRefreshResponse,
    LossUpdateRequest,
)
from app.modules.telegram.models import TelegramTaskPriority
from app.modules.telegram.repository import TelegramRepository

ZERO = Decimal("0")


class LossService:
    def __init__(
        self,
        repository: LossRepository,
        telegram_repository: TelegramRepository | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.repository = repository
        self.telegram_repository = telegram_repository
        self.settings = settings

    async def refresh(
        self, user: User, date_from: date, date_to: date, branch_id: UUID | None
    ) -> LossRefreshResponse:
        self._validate(user, date_from, date_to, branch_id)
        candidates = await self.repository.detect(
            user.tenant_id, date_from, date_to, branch_id
        )
        detected = await self.repository.upsert(
            user.tenant_id, candidates, date_from, date_to
        )
        await self.repository.reconcile_recoveries(
            user.tenant_id, date_from, date_to, branch_id
        )
        await self.repository.dismiss_absent(
            user.tenant_id, candidates, date_from, date_to, branch_id
        )
        response = await self.map(user, date_from, date_to, branch_id)
        return LossRefreshResponse(**response.model_dump(), detected=detected)

    async def map(
        self, user: User, date_from: date, date_to: date, branch_id: UUID | None
    ) -> LossMapResponse:
        self._validate(user, date_from, date_to, branch_id)
        records = await self.repository.list(
            user.tenant_id, date_from, date_to, branch_id
        )
        totals = await self.repository.summary(
            user.tenant_id, date_from, date_to, branch_id
        )
        phones = await self._contact_phones(user, records)
        call_signals = await self.repository.call_recovery_signals(user.tenant_id, records)
        items = [
            self._response(
                item,
                contact_phone=phones.get(item.id),
                call_intelligence=call_signals.get(item.id),
            )
            for item in records
        ]
        items.sort(key=lambda item: item.priority_score, reverse=True)
        return LossMapResponse(
            summary=LossMapSummary(
                estimated_total=totals.estimated_total,
                recovered_total=totals.recovered_total,
                open_count=totals.open_count,
                in_progress_count=totals.in_progress_count,
                booked_count=totals.booked_count,
                recovered_count=totals.recovered_count,
                critical_count=totals.critical_count,
                stage_counts=totals.stage_counts,
                stage_amounts=totals.stage_amounts,
            ),
            items=items,
            total=totals.total_count,
            date_from=date_from,
            date_to=date_to,
            branch_id=branch_id,
            generated_at=datetime.now(UTC),
        )

    async def update(
        self, user: User, opportunity_id: UUID, payload: LossUpdateRequest
    ) -> LossOpportunityResponse:
        if user.role not in {UserRole.OWNER, UserRole.MANAGER, UserRole.ADMINISTRATOR}:
            raise AppError("FORBIDDEN", "Loss workflow is not available for this role", 403)
        item = await self.repository.get(user.tenant_id, opportunity_id)
        if item is None:
            raise AppError("LOSS_NOT_FOUND", "Loss opportunity not found", 404)
        if payload.status in {"booked", "recovered"}:
            raise AppError(
                "LOSS_1C_CONFIRMATION_REQUIRED",
                "Booking, visit or payment must be confirmed by 1C",
                409,
            )
        allowed = {link.branch_id for link in user.branch_links}
        if user.role == UserRole.ADMINISTRATOR and item.branch_id not in allowed:
            raise AppError("BRANCH_FORBIDDEN", "Opportunity is outside your branch scope", 403)
        if payload.recovered_amount is not None:
            item.recovered_amount = payload.recovered_amount
        assigned_user_id = payload.assigned_user_id or item.assigned_user_id
        if payload.status == "in_progress" and assigned_user_id is None:
            raise AppError(
                "LOSS_ASSIGNEE_REQUIRED",
                "Select an employee before starting loss recovery",
                422,
            )
        if payload.status == "recovered" and item.recovered_amount <= ZERO:
            raise AppError(
                "RECOVERED_AMOUNT_REQUIRED",
                "Recovered amount must be greater than zero",
                422,
            )
        item.status = payload.status
        item.assigned_user_id = assigned_user_id
        if payload.status == "in_progress" and "telegram_task_id" not in item.evidence:
            if self.telegram_repository is None:
                raise AppError("TELEGRAM_NOT_CONFIGURED", "Telegram task service is unavailable", 503)
            employee = await self.telegram_repository.get_employee_by_linked_user(
                user.tenant_id, assigned_user_id
            )
            if employee is None or not employee.is_active:
                raise AppError(
                    "TELEGRAM_EMPLOYEE_NOT_LINKED",
                    "The selected Revora employee has no active Telegram account",
                    422,
                )
            task = await self.telegram_repository.create_task(
                tenant_id=user.tenant_id,
                employee_id=employee.id,
                assigned_by_user_id=user.id,
                title=item.title,
                description=(
                    f"{item.description}\n\nСледующее действие: {item.recommended_action}\n"
                    f"Оценка возможности: {item.estimated_amount} {item.currency}."
                ),
                priority=(
                    TelegramTaskPriority.URGENT
                    if item.severity == "critical"
                    else TelegramTaskPriority.HIGH
                ),
                due_at=datetime.now(UTC) + (
                    timedelta(minutes=30)
                    if item.severity == "critical"
                    else timedelta(hours=2)
                ),
            )
            item.evidence = {**item.evidence, "telegram_task_id": str(task.id)}
            await self.telegram_repository.add_audit(
                tenant_id=user.tenant_id,
                actor_user_id=user.id,
                action="loss.recovery_task.created",
                entity_type="loss_opportunity",
                entity_id=item.id,
                changes={"telegram_task_id": str(task.id), "assigned_user_id": str(assigned_user_id)},
            )
        item.resolved_at = (
            datetime.now(UTC) if payload.status in {"booked", "recovered", "dismissed"} else None
        )
        return self._response(item)

    async def _contact_phones(self, user: User, records) -> dict[UUID, str]:
        ciphertexts = await self.repository.contact_phone_ciphertexts(user.tenant_id, records)
        patient_data_key = getattr(self.settings or get_settings(), "patient_data_key", None)
        secret = patient_data_key.get_secret_value() if patient_data_key is not None else ""
        if not secret:
            # Deployments using the legacy 1C contract have only phone hashes.
            # The map remains usable for matching call reports and simply does
            # not expose a callback number until PATIENT_DATA_KEY is configured.
            return {}
        phones: dict[UUID, str] = {}
        for opportunity_id, ciphertext in ciphertexts.items():
            try:
                phones[opportunity_id] = decrypt_sensitive_text(
                    ciphertext, secret, setting_name="PATIENT_DATA_KEY"
                )
            except SensitiveDataProtectionError:
                # A stale row encrypted with a retired key remains matchable by
                # hash, but must never make the whole map unavailable.
                continue
        return phones

    @staticmethod
    def _response(
        item,
        contact_phone: str | None = None,
        call_intelligence: dict[str, object] | None = None,
    ) -> LossOpportunityResponse:
        priority_score, priority_level, priority_reasons = LossService._priority(
            item, contact_phone, call_intelligence
        )
        amount_level, amount_low, amount_high = LossService._amount_level(item)
        recommended_action = item.recommended_action
        signals = (call_intelligence or {}).get("signals")
        if isinstance(signals, dict):
            if signals.get("eligible") is False:
                recommended_action = "Проверить отчёт звонка вручную."
            else:
                recommended_action = {
                    "call_back": "Перезвонить пациенту и зафиксировать результат.",
                    "send_available_times": "Предложить пациенту два доступных времени.",
                    "confirm_booking_in_1c": "Проверить, создана ли согласованная запись в 1С.",
                    "manual_review": "Проверить отчёт звонка вручную.",
                    "do_not_contact": "Не связываться: пациент попросил исключить контакты.",
                }.get(str(signals.get("next_action")), recommended_action)
        return LossOpportunityResponse(
            id=item.id,
            branch_id=item.branch_id,
            assigned_user_id=item.assigned_user_id,
            loss_type=item.loss_type,
            severity=item.severity,
            status=item.status,
            title=item.title,
            description=item.description,
            recommended_action=recommended_action,
            entity_type=item.entity_type,
            entity_id=item.entity_id,
            estimated_amount=item.estimated_amount,
            recovered_amount=item.recovered_amount,
            currency=item.currency,
            confidence=item.confidence,
            evidence=item.evidence,
            contact_phone=contact_phone,
            call_intelligence=call_intelligence,
            priority_score=priority_score,
            priority_level=priority_level,
            priority_reasons=priority_reasons,
            amount_level=amount_level,
            amount_range_low=amount_low,
            amount_range_high=amount_high,
            detected_at=item.detected_at,
            last_detected_at=item.last_detected_at,
        )

    @staticmethod
    def _priority(item, contact_phone, call_intelligence) -> tuple[int, str, list[str]]:
        raw_signals = (call_intelligence or {}).get("signals")
        raw_signals = raw_signals if isinstance(raw_signals, dict) else {}
        if item.status in {"booked", "recovered", "dismissed"}:
            return 0, "excluded", ["Цепочка уже закрыта"]
        if raw_signals.get("do_not_contact") is True:
            return 0, "excluded", ["Пациент попросил больше не связываться"]
        signals = raw_signals if raw_signals.get("eligible") is not False else {}

        score = 25 if item.status == "in_progress" else 35
        reasons: list[str] = []
        if item.severity == "critical":
            score += 20
            reasons.append("Критический обрыв цепочки")
        if contact_phone:
            score += 10
            reasons.append("Телефон доступен")
        else:
            reasons.append("Нет доступного номера")

        attempts = int((call_intelligence or {}).get("attempts") or 0)
        if attempts == 0:
            score += 15
            reasons.append("Попыток связаться ещё не было")
        elif attempts <= 2:
            score += 8
            reasons.append(f"Попыток связаться: {attempts}")
        else:
            score -= 10
            reasons.append(f"Уже было попыток: {attempts}")

        if signals.get("appointment_status") == "accepted":
            score += 20
            reasons.append("В звонке согласована запись")
        elif signals.get("customer_intent") == "high":
            score += 10
            reasons.append("Высокое намерение пациента")
        elif signals.get("customer_intent") == "medium":
            score += 5
            reasons.append("Среднее намерение пациента")

        visit_count = int(item.evidence.get("patient_visit_count") or 0)
        if visit_count > 0:
            score += 5
            reasons.append(f"Пациент уже посещал клинику: {visit_count}")
        if item.evidence.get("doctor_name") or item.evidence.get("direction_name"):
            score += 3
            reasons.append("Врач или направление определены")

        raw_event_at = item.evidence.get("starts_at") or item.evidence.get("created_at")
        try:
            event_at = datetime.fromisoformat(str(raw_event_at))
            if event_at.tzinfo is None:
                event_at = event_at.replace(tzinfo=UTC)
            age_days = max(0, (datetime.now(UTC) - event_at).days)
            if age_days <= 14:
                score += 15
                reasons.append("Событие произошло недавно")
            elif age_days <= 45:
                score += 8
                reasons.append(f"Прошло {age_days} дней")
        except (TypeError, ValueError):
            pass

        score = max(0, min(100, score))
        level = "critical" if score >= 80 else "high" if score >= 60 else "medium" if score >= 35 else "low"
        return score, level, reasons[:4]

    @staticmethod
    def _amount_level(item) -> tuple[str, Decimal | None, Decimal | None]:
        amount = Decimal(item.estimated_amount or 0)
        if amount <= ZERO:
            return "unknown", None, None
        if item.evidence.get("estimation_basis") == "actual_1c_amount":
            return "confirmed", amount, amount
        return (
            "forecast",
            (amount * Decimal("0.75")).quantize(Decimal("0.01")),
            (amount * Decimal("1.25")).quantize(Decimal("0.01")),
        )

    @staticmethod
    def _validate(
        user: User, date_from: date, date_to: date, branch_id: UUID | None
    ) -> None:
        if user.role not in {UserRole.OWNER, UserRole.MANAGER, UserRole.ADMINISTRATOR}:
            raise AppError("FORBIDDEN", "Loss map is not available for this role", 403)
        if date_from > date_to:
            raise AppError("INVALID_DATE_RANGE", "date_from must not be after date_to", 422)
        if (date_to - date_from).days > 366:
            raise AppError("DATE_RANGE_TOO_LARGE", "Loss map range cannot exceed one year", 422)
        allowed = {link.branch_id for link in user.branch_links}
        if branch_id and allowed and branch_id not in allowed:
            raise AppError("BRANCH_FORBIDDEN", "Branch is outside your access scope", 403)
        if user.role == UserRole.ADMINISTRATOR and branch_id is None:
            raise AppError(
                "BRANCH_REQUIRED", "Administrator must select an assigned branch", 422
            )
