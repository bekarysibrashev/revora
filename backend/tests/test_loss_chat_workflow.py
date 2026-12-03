from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
from uuid import uuid4
import json
import pytest

from app.core.errors import AppError
from app.core.config import Settings
from app.modules.ai.analyst.loss_workflow import LossChatWorkflow, PREFIX, context, match_employee
from app.modules.auth.models import UserRole
from app.modules.ai.analyst.loss_workflow import resolve_period


def test_screenshot_question_and_dates_are_understood():
    assert LossChatWorkflow.is_list_request("Так за 1 декабря какие есть клиенты отмененные")
    assert resolve_period("Так за 1 декабря какие есть клиенты отмененные", date(2026,12,3), date(2026,11,1), date(2026,12,3)) == (date(2026,12,1), date(2026,12,1))
    assert resolve_period("за прошлую неделю", date(2026,12,3), None, None) == (date(2026,11,23), date(2026,11,29))
    assert resolve_period("за 1 декабря 2025", date(2026,12,3), None, None) == (date(2025,12,1),date(2025,12,1))
    with pytest.raises(AppError): resolve_period("31 февраля",date(2026,12,3),None,None)


def setup():
    user = NS(id=uuid4(), tenant_id=uuid4(), role=UserRole.OWNER, branch_links=[])
    chat = NS(id=uuid4(), branch_id=None)
    item = NS(id=uuid4(), status="open", contact_phone="+77000000001", title="Отменённый приём", recommended_action="Проверить повторную запись", evidence={"starts_at":"2026-12-01"})
    employee = NS(id=uuid4(), full_name="Айгуль Садыкова", is_active=True, branch_id=None)
    workflow = LossChatWorkflow.__new__(LossChatWorkflow)
    workflow.settings = Settings(_env_file=None)
    workflow.losses = NS(map=AsyncMock(return_value=NS(items=[item])))
    workflow.repository = NS(messages=AsyncMock(return_value=[]), get_session=AsyncMock(return_value=chat))
    async def add_message(**kw):
        return NS(id=uuid4(), **kw)
    workflow.repository.add_message=AsyncMock(side_effect=add_message)
    workflow.telegram = NS(list_employees=AsyncMock(return_value=[employee]), get_employee=AsyncMock(return_value=employee),create_task=AsyncMock(return_value=NS(id=uuid4())),add_audit=AsyncMock())
    workflow.session=NS(scalar=AsyncMock(),flush=AsyncMock())
    async def fetch(user, chat, date_from, date_to, ids=None):
        return [item] if item.status == "open" else []
    workflow.fetch_items=AsyncMock(side_effect=fetch)
    return workflow, user, chat, item, employee


def test_assignee_not_substring_or_ambiguous():
    first=NS(full_name="Айгуль Садыкова")
    other=NS(full_name="Айгуль Иванова")
    assert match_employee("Айгуль", [first,other]) is None
    assert match_employee("Айгулька", [first]) is None
    assert match_employee("Айгуль Садыкова", [first]) is first
    assert match_employee("Айгуль Садыкова", [first, other]) is first

@pytest.mark.asyncio
async def test_misspelled_date_is_delegated_to_model_not_silently_replaced():
    w,u,c,item,e=setup()
    result=await w.handle(u,c,"Так за 1 декаря какие есть клиенты отмененные",date(2026,11,1),date(2026,12,3))
    assert result is None
    w.fetch_items.assert_not_awaited()


@pytest.mark.asyncio
async def test_list_keeps_phones_out_of_model_history_and_persisted_metadata():
    w,u,c,item,e=setup()
    result=await w.handle(u,c,"Покажи упущенные продажи за эту неделю",date(2026,1,1),date(2026,1,2))
    assert result["action"]["items"][0]["phone"]==item.contact_phone
    assert item.contact_phone not in json.dumps(result["assistant_message"].tool_calls)
    assert item.contact_phone not in result["assistant_message"].content


@pytest.mark.asyncio
async def test_prepare_then_confirm_does_not_require_leader_telegram_account():
    w,u,c,item,e=setup()
    data={"ids":[str(item.id)],"date_from":"2026-12-01","date_to":"2026-12-03"}
    result=await w.prepare(u,c,"Поручи Айгуль Садыкова связаться",data)
    assert result["action"]["type"]=="loss_task"
    assert item.contact_phone in result["action"]["description"]
    w.telegram.create_task.assert_not_awaited()
    message=result["assistant_message"]
    message.session_id=c.id
    w.session.scalar.return_value=message
    response=await w.confirm(u,message.id)
    assert response["status"]=="confirmed"
    assert w.telegram.create_task.call_args.kwargs["assigned_by_user_id"]==u.id
    with pytest.raises(AppError):
        await w.confirm(u,message.id)
    assert w.telegram.create_task.await_count==1


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["closed","phone","employee","expired","cancel"])
async def test_changed_or_cancelled_drafts_never_send(change):
    w,u,c,item,e=setup()
    data={"ids":[str(item.id)],"date_from":"2026-12-01","date_to":"2026-12-03"}
    result=await w.prepare(u,c,"Поручи Айгуль Садыкова связаться",data)
    message=result["assistant_message"];message.session_id=c.id
    w.session.scalar.return_value=message
    if change=="closed": item.status="booked"
    if change=="phone": item.contact_phone="+77000000002"
    if change=="employee": e.is_active=False
    if change=="expired":
        d=context(message);d["expires_at"]=(datetime.now(UTC)-timedelta(minutes=1)).isoformat()
        message.tool_calls=[PREFIX+json.dumps(d)]
    if change=="cancel":
        assert (await w.confirm(u,message.id,cancel=True))["status"]=="cancelled"
    else:
        with pytest.raises(AppError): await w.confirm(u,message.id)
    w.telegram.create_task.assert_not_awaited()
