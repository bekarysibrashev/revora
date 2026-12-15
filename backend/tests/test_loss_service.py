from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.core.errors import AppError
from app.core.config import Settings
from app.core.data_protection import encrypt_sensitive_text
from app.modules.auth.models import User, UserRole
from app.modules.losses.repository import (
    LossCandidate,
    LossRepository,
    LossTotals,
    expected_contact_value,
    latest_event_per_episode,
)
from app.modules.losses.service import LossService


def make_user(role: UserRole = UserRole.OWNER) -> User:
    user = User(
        id=uuid4(),
        tenant_id=uuid4(),
        email="loss@example.test",
        full_name="Loss User",
        password_hash="unused",
        role=role,
        is_active=True,
    )
    user.branch_links = []
    return user


def opportunity(status: str = "open"):
    now = datetime(2026, 7, 26, tzinfo=UTC)
    return SimpleNamespace(
        id=uuid4(),
        branch_id=None,
        assigned_user_id=None,
        loss_type="no_show",
        severity="critical",
        status=status,
        title="Неявка",
        description="Описание",
        recommended_action="Позвонить",
        entity_type="appointment",
        entity_id=uuid4(),
        estimated_amount=Decimal("100000"),
        recovered_amount=Decimal("0"),
        currency="KZT",
        confidence=Decimal("0.9"),
        evidence={"basis": "average"},
        detected_at=now,
        last_detected_at=now,
        resolved_at=None,
    )


class FakeLossRepository:
    def __init__(self):
        self.item = opportunity()

    async def detect(self, tenant_id, date_from, date_to, branch_id):
        return [SimpleNamespace()]

    async def upsert(self, tenant_id, candidates, date_from, date_to):
        return len(candidates)

    async def reconcile_recoveries(self, tenant_id, date_from, date_to, branch_id):
        return 0

    async def dismiss_absent(self, tenant_id, candidates, date_from, date_to, branch_id=None):
        return 0

    async def list(self, tenant_id, date_from, date_to, branch_id):
        return [self.item]

    async def summary(self, tenant_id, date_from, date_to, branch_id):
        return LossTotals(
            estimated_total=Decimal("100000"),
            recovered_total=Decimal("0"),
            open_count=1,
            in_progress_count=0,
            booked_count=0,
            recovered_count=0,
            critical_count=1,
            total_count=1832,
            stage_counts={"visit": 1832},
            stage_amounts={"visit": Decimal("100000")},
        )

    async def get(self, tenant_id, opportunity_id):
        return self.item if opportunity_id == self.item.id else None

    async def contact_phone_ciphertexts(self, tenant_id, opportunities):
        return {}

    async def call_recovery_signals(self, tenant_id, opportunities):
        return {}


class FakeTelegramRepository:
    def __init__(self, linked_user_id):
        self.employee = SimpleNamespace(id=uuid4(), linked_user_id=linked_user_id, is_active=True)
        self.tasks = []
        self.audits = []

    async def get_employee_by_linked_user(self, tenant_id, user_id):
        return self.employee if user_id == self.employee.linked_user_id else None

    async def create_task(self, **values):
        task = SimpleNamespace(id=uuid4(), **values)
        self.tasks.append(task)
        return task

    async def add_audit(self, **values):
        self.audits.append(values)


class RecordingSession:
    def __init__(self):
        self.statements = []

    async def execute(self, statement):
        self.statements.append(statement)
        if statement.is_select:
            class EmptyResult:
                def all(self):
                    return []
            return EmptyResult()


@pytest.mark.asyncio
async def test_loss_upsert_batches_large_maps() -> None:
    session = RecordingSession()
    candidate = LossCandidate(
        fingerprint="f",
        branch_id=None,
        loss_type="cancelled",
        severity="warning",
        title="Отмена",
        description="Описание",
        recommended_action="Перезвонить",
        entity_type="appointment",
        entity_id=uuid4(),
        estimated_amount=Decimal("100"),
        confidence=Decimal("0.5"),
        evidence={},
    )

    detected = await LossRepository(session).upsert(
        uuid4(), [candidate] * 1201, date(2026, 6, 1), date(2026, 8, 31)
    )

    assert detected == 1201
    assert sum(not statement.is_select for statement in session.statements) == 3


def test_contact_value_is_probability_weighted() -> None:
    amount, rates = expected_contact_value(
        average_visit=Decimal("50000"),
        leads_total=100,
        leads_won=60,
        appointments_total=100,
        appointments_completed=80,
        revenue_accrual=Decimal("1000000"),
        revenue_payment=Decimal("900000"),
    )

    assert amount == Decimal("21600.00")
    assert rates == {"booking_rate": 0.6, "show_rate": 0.8, "collection_rate": 0.9}


def test_contact_value_uses_conservative_rates_for_sparse_history() -> None:
    amount, rates = expected_contact_value(
        average_visit=Decimal("50000"),
        leads_total=2,
        leads_won=1,
        appointments_total=4,
        appointments_completed=4,
        revenue_accrual=Decimal("0"),
        revenue_payment=Decimal("0"),
    )

    assert amount == Decimal("11156.25")
    assert rates == {"booking_rate": 0.35, "show_rate": 0.75, "collection_rate": 0.85}


def test_multiple_cancellations_of_one_patient_leave_one_latest_case() -> None:
    """A calendar history must not turn one patient into several losses."""
    first = SimpleNamespace(patient_id="patient-1", starts_at=datetime(2026, 9, 3, tzinfo=UTC))
    newest = SimpleNamespace(patient_id="patient-1", starts_at=datetime(2026, 9, 17, tzinfo=UTC))
    another = SimpleNamespace(patient_id="patient-2", starts_at=datetime(2026, 9, 8, tzinfo=UTC))

    rows = latest_event_per_episode(
        [first, another, newest],
        episode_key=lambda row: row.patient_id,
        occurred_at=lambda row: row.starts_at,
    )

    assert {(row.patient_id, row.starts_at) for row in rows} == {
        ("patient-1", newest.starts_at),
        ("patient-2", another.starts_at),
    }


def test_latest_event_per_episode_keeps_one_newest_event() -> None:
    patient = uuid4()
    older = SimpleNamespace(
        patient_id=patient, id=uuid4(), starts_at=datetime(2026, 7, 1, tzinfo=UTC)
    )
    newer = SimpleNamespace(
        patient_id=patient, id=uuid4(), starts_at=datetime(2026, 7, 5, tzinfo=UTC)
    )
    another = SimpleNamespace(
        patient_id=None, id=uuid4(), starts_at=datetime(2026, 7, 3, tzinfo=UTC)
    )

    result = latest_event_per_episode(
        [older, newer, another],
        episode_key=lambda row: row.patient_id or row.id,
        occurred_at=lambda row: row.starts_at,
    )

    assert {row.id for row in result} == {newer.id, another.id}


def test_priority_excludes_an_explicit_do_not_contact_request() -> None:
    score, level, reasons = LossService._priority(
        opportunity(),
        "+77000000000",
        {"attempts": 1, "signals": {"do_not_contact": True}},
    )

    assert score == 0
    assert level == "excluded"
    assert reasons == ["Пациент попросил больше не связываться"]


@pytest.mark.asyncio
async def test_loss_refresh_returns_financial_summary() -> None:
    response = await LossService(FakeLossRepository()).refresh(
        make_user(), date(2026, 7, 1), date(2026, 7, 31), None
    )

    assert response.detected == 1
    assert response.summary.estimated_total == Decimal("100000")
    assert response.summary.critical_count == 1
    assert response.summary.booked_count == 0
    assert response.total == 1832
    assert response.summary.stage_counts == {"visit": 1832}
    assert response.items[0].priority_score == 70
    assert response.items[0].amount_level == "forecast"


@pytest.mark.asyncio
async def test_loss_map_decrypts_phone_only_for_the_response() -> None:
    repository = FakeLossRepository()
    settings = Settings(_env_file=None, patient_data_key="patient-test-key-at-least-24-chars")
    encrypted = encrypt_sensitive_text(
        "+77000000000", settings.patient_data_key.get_secret_value(), setting_name="PATIENT_DATA_KEY"
    )

    async def ciphertexts(tenant_id, opportunities):
        return {repository.item.id: encrypted}

    repository.contact_phone_ciphertexts = ciphertexts
    response = await LossService(repository, settings=settings).map(
        make_user(), date(2026, 7, 1), date(2026, 7, 31), None
    )

    assert response.items[0].contact_phone == "+77000000000"
    assert "contact_phone" not in repository.item.evidence
    assert response.items[0].priority_score == 80


@pytest.mark.asyncio
async def test_call_signals_prioritize_agreed_booking_and_can_exclude_contact() -> None:
    repository = FakeLossRepository()

    async def agreed(tenant_id, opportunities):
        return {
            repository.item.id: {
                "attempts": 1,
                "connected": True,
                "last_call_at": datetime(2026, 7, 27, tzinfo=UTC),
                "last_outcome": "answered",
                "analysis_result": "success",
                "signals": {
                    "eligible": True,
                    "appointment_status": "accepted",
                    "customer_intent": "high",
                    "next_action": "confirm_booking_in_1c",
                    "do_not_contact": False,
                },
            }
        }

    repository.call_recovery_signals = agreed
    response = await LossService(repository).map(
        make_user(), date(2026, 7, 1), date(2026, 7, 31), None
    )
    assert response.items[0].priority_score == 83
    assert response.items[0].recommended_action.startswith("Проверить")

    async def forbidden(tenant_id, opportunities):
        payload = await agreed(tenant_id, opportunities)
        payload[repository.item.id]["signals"]["do_not_contact"] = True
        return payload

    repository.call_recovery_signals = forbidden
    response = await LossService(repository).map(
        make_user(), date(2026, 7, 1), date(2026, 7, 31), None
    )
    assert response.items[0].priority_level == "excluded"
    assert response.items[0].priority_score == 0


@pytest.mark.asyncio
async def test_recovered_loss_requires_amount() -> None:
    repository = FakeLossRepository()
    service = LossService(repository)
    from app.modules.losses.schemas import LossUpdateRequest

    with pytest.raises(AppError) as error:
        await service.update(
            make_user(),
            repository.item.id,
            LossUpdateRequest(status="recovered"),
        )

    assert error.value.code == "LOSS_1C_CONFIRMATION_REQUIRED"


@pytest.mark.asyncio
async def test_starting_recovery_creates_one_linked_telegram_task() -> None:
    repository = FakeLossRepository()
    linked_user_id = uuid4()
    telegram = FakeTelegramRepository(linked_user_id)
    service = LossService(repository, telegram)
    from app.modules.losses.schemas import LossUpdateRequest

    actor = make_user()
    await service.update(
        actor,
        repository.item.id,
        LossUpdateRequest(status="in_progress", assigned_user_id=linked_user_id),
    )
    await service.update(
        actor,
        repository.item.id,
        LossUpdateRequest(status="in_progress", assigned_user_id=linked_user_id),
    )

    assert len(telegram.tasks) == 1
    assert repository.item.evidence["telegram_task_id"] == str(telegram.tasks[0].id)


@pytest.mark.asyncio
async def test_starting_recovery_requires_assignee() -> None:
    repository = FakeLossRepository()
    from app.modules.losses.schemas import LossUpdateRequest

    with pytest.raises(AppError) as error:
        await LossService(repository).update(
            make_user(), repository.item.id, LossUpdateRequest(status="in_progress")
        )

    assert error.value.code == "LOSS_ASSIGNEE_REQUIRED"
