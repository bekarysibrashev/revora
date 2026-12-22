"""Refresh the sales queue when no one has the dashboard open."""

import asyncio
from contextlib import suppress
import logging

from sqlalchemy import select, text
from sqlalchemy.orm import selectinload

from app.core.config import Settings
from app.core.database import AsyncSessionFactory
from app.modules.auth.models import User, UserRole
from app.modules.sales.tasks import list_tasks
from app.modules.tenancy.models import Tenant


logger = logging.getLogger(__name__)


class EmbeddedSalesTasksWorker:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if not self.settings.embedded_sales_tasks_worker or self._task is not None:
            return
        self._task = asyncio.create_task(self._loop(), name="revora-sales-tasks")
        logger.info("Embedded sales tasks worker started")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    async def _loop(self) -> None:
        await asyncio.sleep(5)
        while True:
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Sales tasks refresh failed")
            await asyncio.sleep(self.settings.sales_tasks_refresh_interval_seconds)

    async def run_once(self) -> None:
        async with AsyncSessionFactory() as session:
            tenant_ids = (await session.scalars(select(Tenant.id).where(Tenant.is_active.is_(True)))).all()
        for tenant_id in tenant_ids:
            try:
                async with AsyncSessionFactory() as session:
                    await session.execute(
                        text("SELECT set_config('app.tenant_id', :tenant_id, true)"),
                        {"tenant_id": str(tenant_id)},
                    )
                    owner = await session.scalar(
                        select(User).options(selectinload(User.branch_links)).where(
                            User.tenant_id == tenant_id,
                            User.role == UserRole.OWNER,
                            User.is_active.is_(True),
                        ).limit(1)
                    )
                    if owner is None:
                        continue
                    tasks = await list_tasks(session, owner)
                    await session.commit()
                    logger.info("Sales tasks refreshed tenant=%s tasks=%s", tenant_id, len(tasks.items))
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Sales tasks refresh failed tenant=%s", tenant_id)
