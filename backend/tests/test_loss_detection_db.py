"""Exercise actual loss SQL on a local migrated test database. Never commit data."""
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

import app.models
from app.modules.finance.models import RevenueFact
from app.modules.losses.models import LossOpportunity
from app.modules.losses.repository import LossRepository
from app.modules.sales.models import Appointment, Call, Patient
from app.modules.tenancy.models import Branch, Tenant


@pytest.mark.asyncio
async def test_real_callback_status_missing_price_and_branch_isolation():
    url = os.getenv("TEST_LOSS_DATABASE_URL")
    if not url:
        pytest.skip("requires a local migrated test database")
    target = make_url(url)
    assert target.host in {"127.0.0.1", "localhost"} and target.database.endswith("_test")
    engine = create_async_engine(url)
    try:
        async with AsyncSession(engine) as session:
            tenant = Tenant(id=uuid4(), name="Synthetic", slug=str(uuid4()))
            session.add(tenant)
            await session.flush()
            await session.execute(text("select set_config('app.tenant_id', :t, true)"), {"t": str(tenant.id)})
            branches = [Branch(id=uuid4(), tenant_id=tenant.id, code=n, name=n) for n in ("A", "B")]
            session.add_all(branches)
            await session.flush()
            when = datetime(2026, 1, 1, 12, tzinfo=UTC)
            def add(branch, direction, outcome, seconds, minutes=0):
                session.add(Call(tenant_id=tenant.id, branch_id=branch.id, external_id=str(uuid4()),
                                 phone_hash=branch.code, direction=direction, outcome=outcome,
                                 duration_seconds=seconds, started_at=when + timedelta(minutes=minutes)))
            for branch in branches:
                add(branch, "in", " MISSED ", 20)
                add(branch, "out", "busy", 10, 1)
                add(branch, "in", "Success", 2, 2)
            await session.flush()
            repo = LossRepository(session)
            day = when.date()
            found = await repo.detect(tenant.id, day, day, None)
            assert {c.branch_id for c in found} == {b.id for b in branches}
            assert len(found) == 2 and all(c.estimated_amount == 0 for c in found)
            await repo.upsert(tenant.id, found, day, day)
            add(branches[0], "out", "Success", 15, 3)
            await session.flush()
            assert not await repo.detect(tenant.id, day, day, branches[0].id)
            assert await repo.dismiss_absent(tenant.id, [], day, day, branches[0].id) == 1
            rows = dict((await session.execute(select(LossOpportunity.branch_id, LossOpportunity.status)
                                               .where(LossOpportunity.tenant_id == tenant.id))).all())
            assert rows == {branches[0].id: "dismissed", branches[1].id: "open"}
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_cancellation_followup_and_reopening_with_real_postgres():
    url = os.getenv("TEST_LOSS_DATABASE_URL")
    if not url:
        pytest.skip("requires a local migrated test database")
    target = make_url(url)
    assert target.host in {"127.0.0.1", "localhost"} and target.database.endswith("_test")
    engine = create_async_engine(url)
    try:
        async with AsyncSession(engine) as session:
            tenant = Tenant(id=uuid4(), name="Synthetic", slug=str(uuid4()))
            session.add(tenant)
            await session.flush()
            await session.execute(text("select set_config('app.tenant_id', :t, true)"), {"t": str(tenant.id)})
            first_branch = Branch(id=uuid4(), tenant_id=tenant.id, code="A", name="A")
            other_branch = Branch(id=uuid4(), tenant_id=tenant.id, code="B", name="B")
            session.add_all([first_branch, other_branch])
            await session.flush()
            patient = Patient(id=uuid4(), tenant_id=tenant.id, external_id="1c-test-patient")
            session.add(patient)
            await session.flush()
            when = datetime(2026, 11, 4, 11, tzinfo=UTC)
            first = Appointment(id=uuid4(), tenant_id=tenant.id, branch_id=first_branch.id,
                                patient_id=patient.id, external_id="cancel-1", starts_at=when,
                                status="cancelled")
            second = Appointment(id=uuid4(), tenant_id=tenant.id, branch_id=first_branch.id,
                                 patient_id=patient.id, external_id="cancel-2",
                                 starts_at=when + timedelta(hours=1), status="cancelled")
            session.add(first)
            await session.flush()
            repo = LossRepository(session)
            day = when.date()
            found = [c for c in await repo.detect(tenant.id, day, day, None) if c.entity_type == "appointment"]
            assert len(found) == 1 and found[0].entity_id == first.id
            assert found[0].evidence["patient_external_id"] == "1c-test-patient"
            await repo.upsert(tenant.id, found, day, day)
            case = (await session.scalars(select(LossOpportunity).where(LossOpportunity.tenant_id == tenant.id))).one()
            assert case.status == "open" and case.entity_id == first.id
            session.add(second)
            await session.flush()
            found = [c for c in await repo.detect(tenant.id, day, day, None) if c.entity_type == "appointment"]
            assert len(found) == 1 and found[0].entity_id == second.id
            await repo.upsert(tenant.id, found, day, day)
            await session.refresh(case)
            assert case.status == "open" and case.entity_id == second.id

            session.add(RevenueFact(tenant_id=tenant.id, branch_id=first_branch.id,
                                    patient_id=patient.id, external_id="payment-after-cancel",
                                    recognition_type="payment", occurred_at=when + timedelta(hours=2),
                                    amount=1000))
            await session.flush()
            assert await repo.reconcile_recoveries(tenant.id, day, day, first_branch.id) == 0
            assert case.status == "open"

            later = Appointment(id=uuid4(), tenant_id=tenant.id, branch_id=other_branch.id,
                                patient_id=patient.id, external_id="booking-later",
                                starts_at=when + timedelta(days=10), status="scheduled")
            session.add(later)
            await session.flush()
            assert not [c for c in await repo.detect(tenant.id, day, day, first_branch.id) if c.entity_type == "appointment"]
            assert await repo.reconcile_recoveries(tenant.id, day, day, first_branch.id) == 1
            assert case.status == "booked"

            later.status = "cancelled"
            await session.flush()
            # The original day's view must reopen even though the cancelled
            # follow-up itself falls outside that selected date range.
            same_day_found = [c for c in await repo.detect(tenant.id, day, day, None) if c.entity_type == "appointment"]
            assert len(same_day_found) == 1 and same_day_found[0].entity_id == second.id
            await repo.upsert(tenant.id, same_day_found, day, day)
            await session.refresh(case)
            assert case.status == "open"
            end_day = later.starts_at.date()
            found = [c for c in await repo.detect(tenant.id, day, end_day, None) if c.entity_type == "appointment"]
            assert len(found) == 1 and found[0].entity_id == later.id
            await repo.upsert(tenant.id, found, day, end_day)
            await session.refresh(case)
            assert case.status == "open" and case.entity_id == later.id
            assert case.evidence["starts_at"] == later.starts_at.isoformat()
            # A manually dismissed case must never be reopened by recalculation.
            case.status = "dismissed"
            await session.flush()
            await repo.upsert(tenant.id, found, day, end_day)
            await session.refresh(case)
            assert case.status == "dismissed"
            await session.rollback()
    finally:
        await engine.dispose()
