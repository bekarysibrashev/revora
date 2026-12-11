from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.core.config import Settings, get_settings
from app.core.errors import AppError
from app.modules.agents.contracts import AGENTS, SCHEDULED_AGENTS, RunRequest, ScheduleRequest, TaskRequest
from app.modules.agents.models import AgentRun, AgentSchedule
from app.modules.agents.runtime import enqueue, require_owner, RESERVATION_KZT
from app.modules.auth.dependencies import CurrentUser, SessionDependency
from app.modules.telegram.models import TelegramTask
from app.modules.telegram.repository import TelegramRepository
from app.modules.telegram.schemas import TaskCreateRequest
from app.modules.telegram.service import TelegramService
from app.modules.tenancy.models import Tenant

router = APIRouter(prefix="/agents", tags=["department-agents"])
Config = Annotated[Settings, Depends(get_settings)]


def present(run):
    return {k: getattr(run, k) for k in (
        "id", "agent", "date_from", "date_to", "status", "created_at", "finished_at",
        "report", "sources", "task_ids", "error_code", "model", "reserved_kzt",
        "input_tokens", "output_tokens",
    )}


async def configured_tenant(session, user, settings):
    require_owner(user)
    tenant = await session.get(Tenant, user.tenant_id)
    if not settings.department_worker_enabled or not tenant or tenant.slug != settings.department_tenant_slug:
        raise AppError("AGENT_WORKER_NOT_CONFIGURED", "Рабочий процесс агентов для этой клиники не включён", 503)
    return tenant


@router.get("")
async def overview(user: CurrentUser, session: SessionDependency, settings: Config):
    require_owner(user)
    tenant = await session.get(Tenant, user.tenant_id)
    month = datetime.now(ZoneInfo(tenant.timezone)).strftime("%Y-%m")
    reserved = await session.scalar(select(func.coalesce(func.sum(AgentRun.reserved_kzt), 0)).where(
        AgentRun.tenant_id == user.tenant_id, AgentRun.budget_month == month))
    runs = (await session.scalars(select(AgentRun).where(AgentRun.tenant_id == user.tenant_id)
        .order_by(AgentRun.created_at.desc()).limit(30))).all()
    schedule = await session.get(AgentSchedule, user.tenant_id)
    return {
        "agents": [{"key": k, "title": v[0], "objective": v[1]} for k, v in AGENTS.items()],
        "scheduled_agents": list(SCHEDULED_AGENTS),
        "runs": [present(run) for run in runs],
        "worker_configured": settings.department_worker_enabled and tenant.slug == settings.department_tenant_slug,
        "provider_configured": bool(settings.openai_api_key.get_secret_value()),
        "conversation_text_enabled": settings.department_allow_conversation_text,
        "schedule": {"enabled": bool(schedule and schedule.enabled),
                     "interval_hours": schedule.interval_hours if schedule else 24,
                     "next_run_at": schedule.next_run_at if schedule else None},
        "budget": {"month": month, "limit_kzt": settings.department_monthly_limit_kzt,
                   "reserved_kzt": reserved, "reservation_per_run_kzt": RESERVATION_KZT,
                   "note": "Консервативный резерв отдела, не счёт OpenAI. Другие функции API сюда не входят."},
    }


@router.post("/runs", status_code=202)
async def create_run(payload: RunRequest, user: CurrentUser, session: SessionDependency, settings: Config):
    tenant = await configured_tenant(session, user, settings)
    if payload.date_to > datetime.now(ZoneInfo(tenant.timezone)).date():
        raise AppError("AGENT_PERIOD_INVALID", "Будущий период недоступен для анализа", 422)
    run = await enqueue(session, user, payload.agent, payload.date_from,
                        payload.date_to, str(payload.request_id))
    return present(run)


@router.put("/schedule")
async def schedule(payload: ScheduleRequest, user: CurrentUser, session: SessionDependency, settings: Config):
    require_owner(user)
    if payload.enabled:
        await configured_tenant(session, user, settings)
    values = dict(tenant_id=user.tenant_id, actor_id=user.id, enabled=payload.enabled,
                  interval_hours=payload.interval_hours, next_run_at=datetime.now(UTC))
    await session.execute(insert(AgentSchedule).values(**values).on_conflict_do_update(
        index_elements=["tenant_id"], set_=values))
    return {"enabled": payload.enabled}


@router.post("/runs/{run_id}/tasks")
async def approve_task(run_id: UUID, payload: TaskRequest, user: CurrentUser, session: SessionDependency):
    require_owner(user)
    run = await session.scalar(select(AgentRun).where(AgentRun.id == run_id,
        AgentRun.tenant_id == user.tenant_id).with_for_update())
    if not run:
        raise AppError("AGENT_RUN_NOT_FOUND", "Запуск не найден", 404)
    findings = run.report.get("findings", [])
    if run.status != "completed" or payload.finding_index >= len(findings):
        raise AppError("AGENT_FINDING_UNAVAILABLE", "Предложение недоступно", 422)
    key = str(payload.finding_index)
    if key in run.task_ids:
        return {"task_id": run.task_ids[key], "already_created": True}
    item = findings[payload.finding_index]
    task = await TelegramService(TelegramRepository(session)).create_task(user,
        TaskCreateRequest(employee_id=payload.employee_id, title=item["title"],
            description=(f"Предложение ИИ — проверьте факты перед действием.\n"
                         f"Наблюдение: {item['observation']}\n"
                         f"Действие: {item['proposed_action']}\n"
                         f"Проверка результата: {item['success_check']}\n"
                         f"Период: {run.date_from} — {run.date_to}\n"
                         f"Источники: {', '.join(item['source_ids'])}")[:4000]))
    run.task_ids = {**run.task_ids, key: str(task.id)}
    return {"task_id": task.id, "already_created": False}


@router.get("/tasks")
async def task_results(user: CurrentUser, session: SessionDependency):
    require_owner(user)
    runs = (await session.scalars(select(AgentRun).where(AgentRun.tenant_id == user.tenant_id)
        .order_by(AgentRun.created_at.desc()).limit(100))).all()
    ids = [UUID(v) for run in runs for v in run.task_ids.values()]
    tasks = (await session.scalars(select(TelegramTask).where(
        TelegramTask.tenant_id == user.tenant_id, TelegramTask.id.in_(ids)))).all()
    return {"items": [{"id": t.id, "title": t.title, "status": t.status,
                      "completed_at": t.completed_at, "completion_note": t.completion_note} for t in tasks]}
