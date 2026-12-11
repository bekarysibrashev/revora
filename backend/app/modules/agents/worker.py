"""Runs either inside the API process or as a dedicated worker."""
import asyncio
from contextlib import suppress
from datetime import UTC, datetime
import logging

from sqlalchemy import select

from app.core.config import get_settings
from app.core.database import AsyncSessionFactory
from app.modules.agents.runtime import context, process_one, schedule_due
from app.modules.tenancy.models import Tenant

log = logging.getLogger(__name__)


class DepartmentWorker:
    def __init__(self, settings):
        self.settings = settings
        self.task = None

    def start(self):
        if self.settings.department_worker_enabled and self.settings.department_tenant_slug and self.task is None:
            self.task = asyncio.create_task(self.loop(), name="department-agents")

    async def stop(self):
        if self.task:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
            self.task = None

    async def tick(self):
        async with AsyncSessionFactory() as session:
            tenant = await session.scalar(select(Tenant).where(
                Tenant.slug == self.settings.department_tenant_slug, Tenant.is_active.is_(True)))
            if not tenant:
                return False
            await context(session, tenant.id)
            await schedule_due(session, tenant, datetime.now(UTC))
            await session.commit()
            return await process_one(session, tenant, self.settings)

    async def loop(self):
        while True:
            try:
                busy = await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.error("Department worker tick failed; inspect database/migrations")
                busy = False
            await asyncio.sleep(1 if busy else 30)


if __name__ == "__main__":
    settings = get_settings()
    if not settings.department_worker_enabled or not settings.department_tenant_slug:
        raise SystemExit("Set DEPARTMENT_WORKER_ENABLED and DEPARTMENT_TENANT_SLUG")
    asyncio.run(DepartmentWorker(settings).loop())
