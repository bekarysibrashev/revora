"""End-to-end SQL workflow on a disposable local database, never clinic data."""
import os
from datetime import UTC, date, datetime
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

import app.models
from app.core.config import Settings
from app.core.data_protection import encrypt_sensitive_text
from app.core.errors import AppError
from app.modules.ai.analyst.loss_workflow import LossChatWorkflow
from app.modules.ai.analyst.repository import AnalystRepository
from app.modules.auth.models import User, UserRole
from app.modules.losses.repository import LossRepository
from app.modules.sales.models import Appointment, Patient
from app.modules.telegram.models import TelegramEmployee, TelegramTask
from app.modules.tenancy.models import Tenant, Branch


@pytest.mark.asyncio
async def test_real_sql_list_preview_confirm_and_idempotency():
    url=os.getenv("TEST_LOSS_DATABASE_URL")
    if not url: pytest.skip("requires a disposable local database")
    target=make_url(url)
    assert target.host in {"127.0.0.1","localhost"} and target.database.endswith("_test")
    engine=create_async_engine(url)
    try:
        async with AsyncSession(engine,expire_on_commit=False) as session:
            tenant=Tenant(id=uuid4(),name="Synthetic",slug=str(uuid4()))
            session.add(tenant);await session.flush()
            await session.execute(text("select set_config('app.tenant_id', :t, true)"),{"t":str(tenant.id)})
            branch=Branch(id=uuid4(),tenant_id=tenant.id,code="TEST",name="Test")
            actor=User(id=uuid4(),tenant_id=tenant.id,email=f"{uuid4()}@test.local",full_name="Synthetic Owner",password_hash="x",role=UserRole.OWNER,is_active=True)
            actor.branch_links=[]
            session.add_all([branch,actor]);await session.flush()
            settings=Settings(_env_file=None,patient_data_key="synthetic-only-key-not-a-secret-123")
            phone="+77000000001"
            patient=Patient(id=uuid4(),tenant_id=tenant.id,external_id="test",phone_e164_encrypted=encrypt_sensitive_text(phone,settings.patient_data_key.get_secret_value(),setting_name="PATIENT_DATA_KEY"))
            session.add(patient);await session.flush()
            appointment=Appointment(id=uuid4(),tenant_id=tenant.id,branch_id=branch.id,patient_id=patient.id,external_id="cancel",starts_at=datetime(2026,12,1,10,tzinfo=UTC),status="cancelled")
            employee=TelegramEmployee(id=uuid4(),tenant_id=tenant.id,branch_id=branch.id,role=UserRole.ADMINISTRATOR,telegram_user_id=987654321,telegram_chat_id=987654321,full_name="Айгуль Садыкова",is_active=True,registered_at=datetime.now(UTC),last_seen_at=datetime.now(UTC))
            session.add_all([appointment,employee]);await session.flush()
            losses=LossRepository(session)
            found=await losses.detect(tenant.id,date(2026,9,1),date(2026,12,2),None)
            await losses.upsert(tenant.id,found,date(2026,9,1),date(2026,12,2))
            repository=AnalystRepository(session)
            chat=await repository.create_session(tenant.id,actor.id,"Test",None)
            workflow=LossChatWorkflow(session,repository,settings)
            # Reporting window differs from the stored card's refresh period.
            result=await workflow.handle(actor,chat,"Покажи упущенные продажи за выбранный период",date(2026,12,1),date(2026,12,2))
            assert len(result["action"]["items"])==1
            assert result["action"]["items"][0]["phone"]==phone
            result=await workflow.handle(actor,chat,"Поручи Айгуль Садыкова связаться с этими людьми",date(2026,12,1),date(2026,12,2))
            assert result["action"]["type"]=="loss_task"
            assert phone not in result["assistant_message"].content
            assert not list((await session.scalars(select(TelegramTask).where(TelegramTask.tenant_id==tenant.id))).all())
            draft_id=result["assistant_message"].id
            await workflow.confirm(actor,draft_id)
            tasks=list((await session.scalars(select(TelegramTask).where(TelegramTask.tenant_id==tenant.id))).all())
            assert len(tasks)==1 and phone in tasks[0].description
            assert tasks[0].employee_id==employee.id
            with pytest.raises(AppError): await workflow.confirm(actor,draft_id)
            await session.rollback()
    finally:
        await engine.dispose()
