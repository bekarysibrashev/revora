from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from app.modules.auth.dependencies import CurrentUser
from app.modules.sales.dependencies import get_sales_service
from app.modules.sales.schemas import SalesOverviewResponse
from app.modules.sales.service import SalesService
from app.modules.sales.tasks import TaskAssignee, TaskItem, TaskList, TaskUpdate, list_tasks, task_assignees, update_task
from app.core.database import get_db_session
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(prefix="/sales", tags=["sales"])
SalesServiceDependency = Annotated[SalesService, Depends(get_sales_service)]
SessionDependency = Annotated[AsyncSession, Depends(get_db_session)]


@router.get("/tasks", response_model=TaskList)
async def sales_tasks(user: CurrentUser, session: SessionDependency) -> TaskList:
    return await list_tasks(session, user)


@router.get("/task-assignees", response_model=list[TaskAssignee])
async def sales_task_assignees(user: CurrentUser, session: SessionDependency) -> list[TaskAssignee]:
    return await task_assignees(session, user)


@router.patch("/tasks/{task_id}", response_model=TaskItem)
async def change_sales_task(task_id: UUID, payload: TaskUpdate, user: CurrentUser,
                            session: SessionDependency) -> TaskItem:
    return await update_task(session, user, task_id, payload)


@router.get("/overview", response_model=SalesOverviewResponse)
async def sales_overview(
    date_from: date,
    date_to: date,
    user: CurrentUser,
    service: SalesServiceDependency,
    branch_id: Annotated[UUID | None, Query()] = None,
) -> SalesOverviewResponse:
    return await service.overview(user, date_from, date_to, branch_id)
