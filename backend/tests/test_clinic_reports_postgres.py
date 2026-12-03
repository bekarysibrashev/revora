"""Run only against a disposable PostgreSQL database prepared for this test."""
import asyncio
import os
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.modules.ai.iaz.models import ClinicCallReport
from app.modules.ai.iaz.router import ClinicReportInput, receive_report

URL = os.getenv('REVORA_TEST_PG_URL')
pytestmark = pytest.mark.skipif(not URL, reason='Requires disposable PostgreSQL test database')


def test_tenant_isolation_and_late_retry():
    async def run():
        engine = create_async_engine(URL)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        first = UUID('11111111-1111-4111-8111-111111111111')
        second = UUID('22222222-2222-4222-8222-222222222222')
        stamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
        try:
            async with sessions() as session:
                await session.execute(text("SELECT set_config('app.tenant_id', :tenant, true)"), {'tenant': str(first)})
                agent = SimpleNamespace(tenant_id=first)
                for status in ('complete', 'deleted', 'complete'):
                    await receive_report(ClinicReportInput(local_id='same', source_updated_at=stamp,
                        payload={'id': 'same', 'status': status}), agent, session)
                await session.commit()
            async with sessions() as session:
                await session.execute(text("SELECT set_config('app.tenant_id', :tenant, true)"), {'tenant': str(first)})
                own = (await session.scalars(select(ClinicCallReport).where(ClinicCallReport.local_id == 'same'))).all()
                assert len(own) == 1 and own[0].payload['status'] == 'deleted'
            async with sessions() as session:
                await session.execute(text("SELECT set_config('app.tenant_id', :tenant, true)"), {'tenant': str(second)})
                assert (await session.scalars(select(ClinicCallReport))).all() == []
        finally:
            await engine.dispose()
    asyncio.run(run())


def test_agent_sends_report_over_http():
    async def run():
        import httpx
        from fastapi import FastAPI
        from app.modules.ai.iaz.router import router
        app = FastAPI()
        app.include_router(router, prefix='/api/v1')
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
            response = await client.post('/api/v1/iaz/reports', headers={'X-Agent-Secret': 'test-only-clinic-token'},
                json={'local_id': 'http-call', 'source_updated_at': '2026-01-01T00:00:00Z',
                      'payload': {'id': 'http-call', 'status': 'complete', 'result': {'score': 90}}})
            assert response.status_code == 200, response.text
            assert response.json() == {'status': 'ok'}
    asyncio.run(run())
