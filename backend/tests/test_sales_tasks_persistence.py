from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.modules.auth.models import UserRole
from app.modules.sales import tasks as sales_tasks


@pytest.mark.asyncio
async def test_update_task_commits_before_read_after_write(monkeypatch):
    tenant_id = uuid4()
    task_id = uuid4()
    opportunity_id = uuid4()
    branch_id = uuid4()
    due_at = datetime(2026, 12, 24, 10, tzinfo=UTC)
    task = SimpleNamespace(
        id=task_id,
        tenant_id=tenant_id,
        opportunity_id=opportunity_id,
        assigned_user_id=None,
        due_at=due_at,
        next_action="Старый шаг",
        status="pending",
    )
    case = SimpleNamespace(id=opportunity_id, tenant_id=tenant_id, branch_id=branch_id)

    class Session:
        def __init__(self):
            self.commits = 0
            self.flushed = 0
            self.reads = 0

        async def scalar(self, statement):
            # update_task performs exactly two reads when no assignee changes.
            self.reads += 1
            return task if self.reads == 1 else case

        async def flush(self):
            self.flushed += 1

        async def commit(self):
            self.commits += 1

    session = Session()
    user = SimpleNamespace(
        role=UserRole.OWNER,
        tenant_id=tenant_id,
        branch_links=[],
    )
    saved = sales_tasks.TaskItem(
        id=task_id,
        opportunity_id=opportunity_id,
        title="Тестовая задача",
        loss_type="cancelled",
        priority="warning",
        branch_id=branch_id,
        assigned_user_id=None,
        due_at=due_at,
        next_action="Новый шаг",
        status="pending",
        contact_channel=None,
        contact_result=None,
        last_contact_at=None,
    )

    async def read_after_write(_session, _user):
        return sales_tasks.TaskList(items=[saved], overdue=1, due_today=0)

    monkeypatch.setattr(sales_tasks, "list_tasks", read_after_write)
    result = await sales_tasks.update_task(
        session,
        user,
        task_id,
        sales_tasks.TaskUpdate(next_action="Новый шаг", due_at=due_at),
    )

    assert task.next_action == "Новый шаг"
    assert task.due_at == due_at
    assert session.flushed == 1
    assert session.commits == 1
    assert result.next_action == "Новый шаг"
