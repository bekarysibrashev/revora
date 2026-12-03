"""Server-side loss handoff. Contact details never enter an LLM prompt."""
import json
import re
from hashlib import sha256
from datetime import UTC, date, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select, func

from app.core.errors import AppError
from app.modules.ai.models import AIChatMessage, AIChatSession
from app.modules.auth.models import UserRole
from app.modules.losses.repository import LossRepository
from app.modules.losses.models import LossOpportunity
from app.modules.losses.service import LossService
from app.modules.telegram.models import TelegramTaskPriority
from app.modules.telegram.repository import TelegramRepository

PREFIX = "loss-workflow:"
LIMIT = 10

MONTHS = {name: index for index, name in enumerate(("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября", "декабря"), 1)}

def resolve_period(content, today, date_from, date_to):
    match = re.search(r"\b(\d{1,2})\s+(" + "|".join(MONTHS) + r")(?:\s+(\d{4}))?\b", content, re.I)
    if match:
        try:
            day = date(int(match[3] or today.year), MONTHS[match[2].lower()], int(match[1]))
        except ValueError as exc:
            raise AppError("AI_DATE_RANGE_INVALID", "Такой даты нет в календаре", 422) from exc
        return day, day
    if "прошлую неделю" in content.lower():
        monday = today - timedelta(days=today.weekday())
        return monday - timedelta(days=7), monday - timedelta(days=1)
    if re.search(r"эт[уаой]+\s+недел", content, re.I):
        return today - timedelta(days=today.weekday()), today
    if "вчера" in content.lower():
        return today - timedelta(days=1), today - timedelta(days=1)
    if "сегодня" in content.lower():
        return today, today
    return date_from, date_to

LOSS_TOOL = {"type":"function", "name":"find_loss_cases", "description":"Показать конкретные открытые случаи карты потерь: отмены без перезаписи, неявки, пропущенные звонки без обратного контакта. Пользователь видит карточки и телефоны отдельно; модель получает только количество. Используй для вопросов о пациентах/клиентах и потерях, а не sales_overview. Не утверждай отсутствие доступа к карточкам.", "strict":True,
    "parameters":{"type":"object", "properties":{"date_from":{"type":["string","null"],"description":"Начало периода YYYY-MM-DD"},"date_to":{"type":["string","null"],"description":"Конец периода YYYY-MM-DD"}},"required":["date_from","date_to"],"additionalProperties":False}}


def context(message):
    for value in message.tool_calls or []:
        if isinstance(value, str) and value.startswith(PREFIX):
            return json.loads(value[len(PREFIX):])
    return None


def match_employee(text, employees):
    matches = []
    for employee in employees:
        aliases = [employee.full_name, *employee.full_name.split()]
        lengths = [len(alias) for alias in aliases if len(alias) >= 3 and re.search(r"(?<!\w)" + re.escape(alias) + r"(?!\w)", text, re.I)]
        if lengths:
            matches.append((max(lengths), employee))
    if not matches:
        return None
    best = max(score for score, _ in matches)
    winners = [employee for score, employee in matches if score == best]
    return winners[0] if len(winners) == 1 else None


class LossChatWorkflow:
    def __init__(self, session, repository, settings):
        self.session, self.repository, self.settings = session, repository, settings
        self.loss_repo = LossRepository(session)
        self.losses = LossService(self.loss_repo, settings=settings)
        self.telegram = TelegramRepository(session)

    @staticmethod
    def is_list_request(content):
        return bool(re.search(r"упущенн|потер[ьяие]|отмен|неявк|не приш[её]л", content, re.I)) and not bool(re.search(r"отправ|поруч|назнач|постав.*задач", content, re.I))

    async def handle(self, user, chat, content, date_from, date_to):
        if user.role not in {UserRole.OWNER, UserRole.MANAGER}:
            return None
        history = await self.repository.messages(user.tenant_id, chat.id)
        latest = next((context(m) for m in reversed(history) if context(m) and context(m).get("kind") in {"list", "draft"}), None)
        is_task = bool(re.search(r"отправ|поруч|назнач|постав.*задач", content, re.I))
        if is_task and not latest:
            return await self.save(user, chat, content, "Сначала попросите: «Покажи упущенные продажи за эту неделю». Затем укажите имя и фамилию сотрудника: «Поручи Айгуль Садыкова связаться с этими людьми». Перед отправкой я покажу номера и черновик задания.", {"kind": "help", "ids": [], "date_from": str(date_from), "date_to": str(date_to)}, None)
        if not self.is_list_request(content) and not (is_task and latest):
            return None
        if is_task:
            return await self.prepare(user, chat, content, latest)
        # Let the model resolve colloquial/misspelled dates through the
        # bounded tool instead of silently using the dashboard's date range.
        named_date = re.search(r"\bза\s+\d{1,2}\s+([а-яё]+)", content, re.I)
        if named_date and named_date[1].lower() not in MONTHS:
            return None
        today = datetime.now(ZoneInfo(self.settings.timezone)).date()
        date_from, date_to = resolve_period(content, today, date_from, date_to)
        data, action, payload = await self.report(user, chat, date_from, date_to)
        items = action["items"]
        answer = (f"Случаи для проверки за {date_from} — {date_to}. Показываю {len(items)}, максимум {LIMIT} за одно задание. Это потенциальные потери, а не подтверждённые. Можно поручить связаться с показанными людьми, указав имя сотрудника."
                  if items else "В рассчитанной карте за этот период открытых случаев не найдено. Это не доказывает отсутствие потерь: проверьте период и пересчитайте карту потерь после синхронизации. Данные неподключённых источников сюда не входят.")
        return await self.save(user, chat, content, answer, data, action)

    async def report(self, user, chat, date_from, date_to):
        items = await self.fetch_items(user, chat, date_from, date_to)
        data = {"kind": "list", "ids": [str(item.id) for item in items], "date_from": str(date_from), "date_to": str(date_to)}
        action = {"type": "loss_cases", "items": [self.card(item) for item in items], "date_from": str(date_from), "date_to": str(date_to)}
        payload = {"date_from": str(date_from), "date_to": str(date_to), "shown_count":len(items), "limit":LIMIT,
            "note":"Карточки с номерами показаны пользователю отдельно. Это только открытые рассчитанные случаи, не все отменённые записи. Пустой список не доказывает отсутствие потерь или полноту синхронизации."}
        return data, action, payload

    @staticmethod
    def card(item):
        return {"id": str(item.id), "phone": item.contact_phone, "reason": item.title,
                "event_at": str(item.evidence.get("starts_at") or item.evidence.get("started_at") or "Не передано"),
                "next_action": item.recommended_action}

    async def current_items(self, user, chat, data):
        return await self.fetch_items(user, chat, date.fromisoformat(data["date_from"]), date.fromisoformat(data["date_to"]), data["ids"])

    async def fetch_items(self, user, chat, date_from, date_to, ids=None):
        self.losses._validate(user, date_from, date_to, chat.branch_id)
        # A case's last refresh period is not its event date. Reuse cards
        # across reporting windows, but recheck their canonical evidence.
        event = func.coalesce(*(LossOpportunity.evidence[key].astext for key in ("starts_at", "started_at", "created_at", "event_at")))
        query = select(LossOpportunity).where(LossOpportunity.tenant_id == user.tenant_id,
            LossOpportunity.status == "open", event >= date_from.isoformat(),
            event < (date_to + timedelta(days=1)).isoformat())
        if chat.branch_id:
            query = query.where(LossOpportunity.branch_id == chat.branch_id)
        if ids is not None:
            query = query.where(LossOpportunity.id.in_([UUID(value) for value in ids]))
        records = list((await self.session.scalars(query.order_by(event.desc(), LossOpportunity.id).limit(LIMIT))).all())
        candidates = await self.loss_repo.detect(user.tenant_id, date_from, date_to, chat.branch_id)
        active = {(candidate.fingerprint, candidate.entity_id) for candidate in candidates}
        records = [record for record in records if (record.fingerprint, record.entity_id) in active]
        phones = await self.losses._contact_phones(user, records)
        return [self.losses._response(record, contact_phone=phones.get(record.id)) for record in records]

    async def prepare(self, user, chat, content, data):
        items = await self.current_items(user, chat, data)
        employees = [e for e in await self.telegram.list_employees(user.tenant_id) if e.is_active and (chat.branch_id is None or e.branch_id == chat.branch_id)]
        employee = match_employee(content, employees)
        if employee is None:
            raise AppError("ASSIGNEE_REQUIRED", "Укажите однозначно имя и фамилию исполнителя. Доступны: " + ", ".join(e.full_name for e in employees), 422)
        ready = [item for item in items if item.contact_phone]
        if not ready:
            raise AppError("LOSS_CONTACTS_UNAVAILABLE", "В показанных открытых случаях нет доступных номеров. Задание не создано.", 422)
        ids = [str(item.id) for item in ready]
        draft = {**data, "kind": "draft", "ids": ids, "employee_id": str(employee.id), "status": "pending", "expires_at": (datetime.now(UTC) + timedelta(minutes=30)).isoformat()}
        description = self.description(ready)
        draft["description_hash"] = sha256(description.encode()).hexdigest()
        action = {"type": "loss_task", "id": None, "assignee_name": employee.full_name, "title": "Связаться с пациентами: проверить возможность повторной записи", "description": description, "omitted": len(items) - len(ready)}
        result = await self.save(user, chat, content, "Черновик готов. Проверьте исполнителя и номера. До подтверждения ничего не отправлено.", draft, action)
        result["action"]["id"] = str(result["assistant_message"].id)
        return result

    @staticmethod
    def description(items):
        return "Свяжитесь с указанными людьми, уточните ситуацию и предложите запись, если она нужна. Не утверждайте, что пациент потерян.\n\n" + "\n\n".join(
            f"{index}. {item.contact_phone}\n{item.title[:150]}\n{item.recommended_action[:150]}" for index, item in enumerate(items, 1))

    async def save(self, user, chat, content, answer, data, action):
        from app.modules.ai.analyst.security import redact_personal_data
        safe_content, _ = redact_personal_data(content)
        message = await self.repository.add_message(tenant_id=user.tenant_id, session=chat, user_id=user.id, role="user", content=safe_content)
        response = await self.repository.add_message(tenant_id=user.tenant_id, session=chat, user_id=None, role="assistant", content=answer, tool_calls=[PREFIX + json.dumps(data)], model=None)
        return {"user_message": message, "assistant_message": response, "action": action}

    async def confirm(self, user, message_id, cancel=False):
        if user.role not in {UserRole.OWNER, UserRole.MANAGER}:
            raise AppError("FORBIDDEN", "Только руководитель может отправить задание", 403)
        message = await self.session.scalar(select(AIChatMessage).join(AIChatSession, AIChatSession.id == AIChatMessage.session_id).where(
            AIChatMessage.id == message_id, AIChatMessage.tenant_id == user.tenant_id,
            AIChatSession.tenant_id == user.tenant_id, AIChatSession.user_id == user.id,
            AIChatSession.is_archived.is_(False)).with_for_update(of=AIChatMessage))
        data = context(message) if message else None
        if not data or data.get("kind") != "draft":
            raise AppError("DRAFT_NOT_FOUND", "Черновик не найден", 404)
        if data["status"] != "pending" or datetime.fromisoformat(data["expires_at"]) <= datetime.now(UTC):
            raise AppError("DRAFT_EXPIRED", "Черновик уже обработан или устарел", 409)
        chat = await self.repository.get_session(user.tenant_id, user.id, message.session_id)
        from app.modules.ai.analyst.service import AnalystService
        AnalystService._validate_branch(user, chat.branch_id)
        if cancel:
            data["status"] = "cancelled"
            task = None
        else:
            employee = await self.telegram.get_employee(user.tenant_id, UUID(data["employee_id"]))
            if employee is None or not employee.is_active or (chat.branch_id is not None and employee.branch_id != chat.branch_id):
                raise AppError("ASSIGNEE_UNAVAILABLE", "Исполнитель больше недоступен", 409)
            items = await self.current_items(user, chat, data)
            if len(items) != len(data["ids"]) or any(not item.contact_phone for item in items):
                raise AppError("LOSS_CONTEXT_CHANGED", "Список случаев изменился. Получите новый список и черновик", 409)
            if sha256(self.description(items).encode()).hexdigest() != data["description_hash"]:
                raise AppError("LOSS_CONTEXT_CHANGED", "Номера или описание изменились. Получите новый черновик", 409)
            task = await self.telegram.create_task(tenant_id=user.tenant_id, employee_id=employee.id, assigned_by_user_id=user.id,
                title="Связаться с пациентами: проверить возможность повторной записи", description=self.description(items), priority=TelegramTaskPriority.NORMAL, due_at=None)
            data["status"] = "confirmed"
            data["task_id"] = str(task.id)
            await self.telegram.add_audit(tenant_id=user.tenant_id, actor_user_id=user.id, action="ai.loss_task.confirmed", entity_type="telegram_task", entity_id=task.id, changes={"cases_count": len(items), "employee_id": str(employee.id)})
        message.tool_calls = [PREFIX + json.dumps(data)]
        await self.session.flush()
        return {"status": data["status"], "task_id": task.id if task else None}
