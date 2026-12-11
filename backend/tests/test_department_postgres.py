"""Opt-in integration tests; only a disposable localhost PostgreSQL is accepted."""
import asyncio
from datetime import UTC, date, datetime
import os
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from sqlalchemy.orm import selectinload

import app.models
from app.core.config import Settings
from app.modules.agents import runtime
from app.modules.agents.contracts import AGENTS, TaskRequest
from app.modules.agents.models import AgentRun, AgentSchedule
from app.modules.agents.router import approve_task
from app.modules.agents.sources import Collector
from app.modules.auth.models import User, UserRole
from app.modules.tenancy.models import Tenant
from app.modules.telegram.models import TelegramEmployee

URL = os.getenv("DEPARTMENT_TEST_PG_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="Requires disposable local PostgreSQL")


def test_durable_run_isolation_and_budget(monkeypatch):
    assert "@127.0.0.1:55439/" in URL, "Never run this against a clinic database"
    async def fake_analyze(settings, agent, sources):
        return {"summary": "Тестовый отчёт", "limitations": ["Тест"],
                "findings": []}, {"prompt_tokens": 20, "completion_tokens": 10}
    monkeypatch.setattr(runtime, "analyze", fake_analyze)
    async def scenario():
        engine = create_async_engine(URL)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        tenant_id, user_id = uuid4(), uuid4()
        settings = Settings(openai_api_key="fake-no-network", department_monthly_limit_kzt=400)
        try:
            async with sessions() as session:
                tenant = Tenant(id=tenant_id, slug=f"test-{tenant_id}", name="Synthetic",
                                timezone="Asia/Almaty", currency="KZT", is_active=True)
                session.add(tenant)
                await session.flush()
                user = User(id=user_id, tenant_id=tenant_id, email=f"{user_id}@example.invalid",
                    full_name="Test owner", password_hash="not-a-password", role=UserRole.OWNER,
                    is_active=True, branch_links=[])
                session.add(user)
                await session.commit()
                await runtime.context(session, tenant_id)
                first = await runtime.enqueue(session, user, "marketing", date(2026,12,1),
                                              date(2026,12,2), "repeat")
                again = await runtime.enqueue(session, user, "marketing", date(2026,12,1),
                                              date(2026,12,2), "repeat")
                assert first.id == again.id
                first_id = first.id
                await session.commit()
                # All real collectors must be able to read the migrated schema.
                for agent in AGENTS:
                    run = AgentRun(id=uuid4(), tenant_id=tenant_id, agent=agent,
                                   date_from=date(2026,12,1), date_to=date(2026,12,2))
                    sources = await Collector(session, settings, tenant.timezone).collect(user, run)
                    assert sources
                    assert not any(s["payload"].get("unavailable") for s in sources), (agent, sources)
                await session.rollback()
            async with sessions() as session:
                tenant = await session.get(Tenant, tenant_id)
                assert await runtime.process_one(session, tenant, settings)
                await runtime.context(session, tenant_id)
                run = await session.get(AgentRun, first_id)
                assert run.status == "completed", run.error_code
                assert run.reserved_kzt == 200 and run.input_tokens == 20
                run.report = {"findings": [{"title": "Тестовое поручение",
                    "observation": "Нужно проверить обращения", "proposed_action": "Проверить",
                    "success_check": "Проверка выполнена", "source_ids": ["marketing"]}]}
                employee = TelegramEmployee(id=uuid4(), tenant_id=tenant_id,
                    full_name="Synthetic employee", role="administrator",
                    telegram_user_id=uuid4().int % 100000000000,
                    telegram_chat_id=uuid4().int % 100000000000,
                    is_active=True, registered_at=datetime.now(UTC), last_seen_at=datetime.now(UTC))
                session.add(employee)
                await session.commit()
                employee_id = employee.id
            async def confirm():
                async with sessions() as session:
                    await runtime.context(session, tenant_id)
                    user = await session.scalar(select(User).where(User.id == user_id)
                        .options(selectinload(User.branch_links)))
                    response = await approve_task(first_id, TaskRequest(finding_index=0,
                        employee_id=employee_id), user, session)
                    await session.commit()
                    return str(response["task_id"])
            confirmations = await asyncio.gather(confirm(), confirm())
            assert confirmations[0] == confirmations[1]
            # Concurrent reservations against the remaining 200 cannot both pass.
            async def competing(key):
                async with sessions() as session:
                    await runtime.context(session, tenant_id)
                    user = await session.get(User, user_id)
                    run = await runtime.enqueue(session, user, "sales", date(2026,12,1), date(2026,12,2), key)
                    ok = await runtime.reserve(session, tenant_id, run, datetime.now(UTC).strftime("%Y-%m"), 400)
                    await session.commit()
                    return ok
            assert sum(await asyncio.gather(competing("second"), competing("third"))) == 1
            # Exercise RLS with a non-superuser role, not merely application filters.
            async with sessions() as session:
                await session.execute(text("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='department_test_reader') THEN CREATE ROLE department_test_reader NOLOGIN; END IF; END $$"))
                await session.execute(text("GRANT SELECT ON department_agent_runs TO department_test_reader"))
                await session.commit()
                await session.execute(text("SET LOCAL ROLE department_test_reader"))
                await runtime.context(session, uuid4())
                assert (await session.scalars(select(AgentRun))).all() == []
                await session.rollback()
        finally:
            await engine.dispose()
    asyncio.run(scenario())
