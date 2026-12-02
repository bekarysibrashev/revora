"""Exercise the actual follow-up predicate against isolated synthetic rows."""
from datetime import UTC, datetime, timedelta
import asyncio
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from app.modules.losses.repository import (
    LossCandidate, LossRepository, latest_event_per_episode, unresolved_appointment_conditions,
)
from app.modules.sales.models import Appointment


@pytest.mark.parametrize(
    ("later_status", "same_patient", "same_tenant", "expected"),
    [
        (None, True, True, True),
        ("scheduled", True, True, False),
        ("completed", True, True, False),
        ("cancelled", True, True, True),
        ("no_show", True, True, True),
        ("transferred", True, True, True),
        ("scheduled", False, True, True),
        ("scheduled", True, False, True),
    ],
)
def test_cancelled_appointment_followup(later_status, same_patient, same_tenant, expected):
    tenant, patient, original = uuid4(), uuid4(), uuid4()
    day = datetime(2026, 11, 4, 11, tzinfo=UTC)
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text("""CREATE TABLE appointments (
            id CHAR(32) PRIMARY KEY, tenant_id CHAR(32), patient_id CHAR(32),
            starts_at DATETIME, status TEXT
        )"""))
        rows = [{"id": original.hex, "tenant": tenant.hex, "patient": patient.hex,
                 "starts": day.replace(tzinfo=None), "status": "cancelled"}]
        if later_status:
            rows.append({"id": uuid4().hex,
                         "tenant": tenant.hex if same_tenant else uuid4().hex,
                         "patient": patient.hex if same_patient else uuid4().hex,
                         "starts": (day + timedelta(days=10)).replace(tzinfo=None),
                         "status": later_status})
        connection.execute(text("INSERT INTO appointments VALUES (:id, :tenant, :patient, :starts, :status)"), rows)
    with Session(engine) as session:
        statement = select(Appointment.id).where(*unresolved_appointment_conditions(
            tenant, day - timedelta(hours=1), day + timedelta(hours=1)))
        assert (original in session.scalars(statement).all()) is expected
    engine.dispose()


def test_missing_patient_is_not_matched_by_guessing():
    engine = create_engine("sqlite://")
    tenant, original = uuid4(), uuid4()
    day = datetime(2026, 11, 4, 11, tzinfo=UTC)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE appointments (id CHAR(32), tenant_id CHAR(32), patient_id CHAR(32), starts_at DATETIME, status TEXT)"))
        connection.execute(text("INSERT INTO appointments VALUES (:id, :tenant, NULL, :starts, 'cancelled')"),
                           {"id": original.hex, "tenant": tenant.hex, "starts": day.replace(tzinfo=None)})
    with Session(engine) as session:
        statement = select(Appointment.id).where(*unresolved_appointment_conditions(
            tenant, day - timedelta(hours=1), day + timedelta(hours=1)))
        assert session.scalars(statement).all() == []
    engine.dispose()


def test_repeated_cancellations_keep_the_newest_event_for_each_patient():
    patient, other = uuid4(), uuid4()
    day = datetime(2026, 11, 4, 11, tzinfo=UTC)
    rows = [SimpleNamespace(patient=patient, time=day),
            SimpleNamespace(patient=patient, time=day + timedelta(days=1)),
            SimpleNamespace(patient=other, time=day)]
    result = latest_event_per_episode(rows, episode_key=lambda row: row.patient,
                                      occurred_at=lambda row: row.time)
    assert len(result) == 2
    assert next(row for row in result if row.patient == patient).time == day + timedelta(days=1)


def test_upsert_keeps_current_event_and_respects_manual_dismissal():
    session = AsyncMock()
    session.execute.return_value.all = Mock(return_value=[])
    day = datetime(2026, 11, 4, 11, tzinfo=UTC)
    candidate = LossCandidate(
        fingerprint="a" * 64, branch_id=None, loss_type="cancelled", severity="warning",
        title="Отменённый приём", description="Проверить", recommended_action="Проверить",
        entity_type="appointment", entity_id=uuid4(), estimated_amount=Decimal(0),
        confidence=Decimal("0.3"), evidence={"starts_at": day.isoformat()},
    )
    assert asyncio.run(LossRepository(session).upsert(uuid4(), [candidate], day.date(), day.date())) == 1
    sql = str(session.execute.await_args.args[0].compile())
    assert "entity_id = CASE" in sql
    assert "status = CASE" in sql
    assert "resolved_at = CASE" in sql
    assert "evidence = CASE" in sql
