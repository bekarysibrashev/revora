"""Read-only collectors. All queries explicitly scope the clinic."""
from datetime import UTC, datetime, time, timedelta
import json
import re
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.modules.agents.models import AgentRun
from app.modules.ai.analyst.security import redact_personal_data
from app.modules.ai.analyst.tools import _privacy_safe_payload
from app.modules.ai.call_quality.models import CallQualityAnalysis
from app.modules.ai.iaz.models import ClinicCallReport
from app.modules.analytics.repository import AnalyticsRepository
from app.modules.analytics.service import AnalyticsService
from app.modules.marketing.repository import MarketingRepository
from app.modules.marketing.service import MarketingService
from app.modules.sales.repository import SalesRepository
from app.modules.sales.service import SalesService
from app.modules.sales.models import Call
from app.modules.whatsapp.models import WhatsAppConversation, WhatsAppMessage
from app.modules.whatsapp.security import decrypt_contact


def clean_text(value):
    value = str(value)
    # Remove secrets before PII and truncation: neither may split a credential.
    value = re.sub(r"(?:sk-[\w-]{12,}|rvo1\.[\w.-]+|Bearer\s+\S+|\b\d{6,12}:[A-Za-z0-9_-]{25,})",
                   "[SECRET]", value, flags=re.IGNORECASE)
    value = re.sub(r"(?i)((?:api[_ -]?key|access[_ -]?token|password|пароль|токен|секрет)\s*[:=]\s*)[\"']?[^\s\"'&,;]+",
                   r"\1[SECRET]", value)
    value = re.sub(r"(?<!\w)(?:\+?7|8)(?:[\s().-]*\d){10}(?!\d)",
                   "[ТЕЛЕФОН УДАЛЁН]", value)
    return redact_personal_data(value)[0]


def bounded(value, depth=0):
    if depth > 8:
        return "[ограничена глубина]"
    if isinstance(value, dict):
        return {k: bounded(v, depth+1) for k, v in value.items()
                if not any(x in k.lower() for x in ("token", "password", "secret", "ciphertext", "recording_url"))}
    if isinstance(value, list):
        result = [bounded(x, depth+1) for x in value[:10]]
        if len(value) > 10:
            result.append({"omitted_items": len(value)-10})
        return result
    if isinstance(value, str):
        return clean_text(value)[:1000]
    return value


def source(key, payload, as_of=None, note=""):
    payload = bounded(_privacy_safe_payload(payload))
    # Never cut JSON in the middle. Report explicitly if a source is too large.
    if len(json.dumps(payload, ensure_ascii=False).encode()) > 11000:
        payload = {"available_but_too_large": True,
                   "limitation": "Источник превышает лимит; полный анализ не выполнен"}
    return {"id": key, "data_as_of": str(as_of) if as_of else None,
            "note": note, "payload": payload}


def department_digest(rows):
    reports, seen = [], set()
    for row in rows:
        if row.agent in seen:
            continue
        seen.add(row.agent)
        report = row.report or {}
        reports.append({"agent": row.agent,
            "period": [str(row.date_from), str(row.date_to)],
            "created_at": row.created_at.isoformat(),
            "summary": str(report.get("summary", ""))[:200],
            "limitations": [str(x)[:100] for x in report.get("limitations", [])[:2]],
            "proposals": [{"title": str(f.get("title", ""))[:60],
                "action": str(f.get("proposed_action", ""))[:90]}
                for f in report.get("findings", [])[:2]],
            "digest_only": True})
    return {"reports": reports, "partial_reports": True}


def marketing_evidence(payload):
    """Keep measurements, not upstream heuristic advice, as model evidence."""
    payload = dict(payload)
    payload.pop("recommendations", None)
    payload.pop("alerts", None)
    payload["interpretation_limits"] = [
        "Ноль leads не равен нулю WhatsApp-диалогов: это разные события Meta.",
        "purchases и attributed_revenue не доказывают отсутствие оплат клиники; нужна проверенная атрибуция.",
        "Ноль landing_page_views не является проблемой для рекламы с переходом сразу в WhatsApp.",
        "Без согласованного KPI, достаточной выборки и проверки отслеживания нельзя рекомендовать остановку или изменение бюджета.",
        "Не оценивай конверсию как низкую или высокую без предоставленного целевого значения или сопоставимого ориентира.",
    ]
    return payload


class Collector:
    def __init__(self, session, settings, timezone):
        self.session, self.settings, self.timezone = session, settings, timezone

    async def collect(self, user, run):
        result = []
        names = {
            "marketing": ["quality", "marketing"],
            "sales": ["quality", "sales"],
            "whatsapp": ["whatsapp"],
            "calls": ["calls", "clinic_calls"],
            "data_quality": ["quality"],
            "director": ["quality", "department"],
        }[run.agent]
        for name in names:
            try:
                # A broken source must not poison the transaction for other sources.
                async with self.session.begin_nested():
                    result.append(await getattr(self, name)(user, run))
            except Exception:
                result.append(source(name, {"unavailable": True},
                                     note="Источник недоступен; выводы по нему невозможны"))
        return result

    def bounds(self, run):
        tz = ZoneInfo(self.timezone)
        return (datetime.combine(run.date_from, time.min, tz),
                datetime.combine(run.date_to + timedelta(days=1), time.min, tz))

    async def quality(self, user, run):
        report = await AnalyticsService(AnalyticsRepository(self.session)).quality(
            user, run.date_from, run.date_to, None)
        return source("quality", report.model_dump(mode="json"),
                      note="Свежесть смотрите отдельно в datasets.latest_at, не по generated_at")

    async def marketing(self, user, run):
        report = await MarketingService(MarketingRepository(self.session)).meta_overview(
            user, run.date_from, run.date_to)
        payload = marketing_evidence(report.model_dump(mode="json"))
        return source("marketing", payload, report.data_as_of,
                      "Лиды Meta не равны пациентам или оплатам. Нули оплат без атрибуции не доказывают отсутствие продаж. Списки ограничены первыми 10 элементами.")

    async def sales(self, user, run):
        report = await SalesService(SalesRepository(self.session)).overview(
            user, run.date_from, run.date_to, None)
        return source("sales", report.model_dump(mode="json"),
                      note="Это сводка, не доказательство потери конкретного пациента.")

    async def whatsapp(self, user, run):
        start, end = self.bounds(run)
        conversations = (await self.session.scalars(select(WhatsAppConversation).where(
            WhatsAppConversation.tenant_id == user.tenant_id,
            WhatsAppConversation.last_message_at >= start,
            WhatsAppConversation.last_message_at < end,
        ).order_by(WhatsAppConversation.last_message_at.desc()).limit(6))).all()
        items = []
        for i, conv in enumerate(conversations[:5]):
            messages = (await self.session.scalars(select(WhatsAppMessage).where(
                WhatsAppMessage.tenant_id == user.tenant_id,
                WhatsAppMessage.conversation_id == conv.id,
                WhatsAppMessage.is_draft.is_(False),
                WhatsAppMessage.created_at < end,
            ).order_by(WhatsAppMessage.created_at.desc()).limit(11))).all()
            turns = []
            for msg in reversed(messages[:10]):
                body = None
                if self.settings.department_allow_conversation_text and msg.body_ciphertext:
                    body = clean_text(decrypt_contact(msg.body_ciphertext,
                        self.settings.whatsapp_data_key.get_secret_value()))[:400]
                turns.append({"direction": msg.direction, "sender": msg.sender_kind,
                    "status": msg.status, "at": msg.created_at.isoformat(), "text": body})
            items.append({"conversation": f"Диалог {i+1}", "state": conv.state,
                "unread": conv.unread_count, "turns": turns, "history_truncated": len(messages)>10})
        return source("whatsapp", {"items": items, "sample_only": True,
            "more_conversations": len(conversations)>5,
            "text_enabled": self.settings.department_allow_conversation_text},
            max((x.last_message_at for x in conversations), default=None),
            "Выборка до 5 последних диалогов, по 10 сообщений. Это не проверка всех переписок.")

    async def calls(self, user, run):
        start, end = self.bounds(run)
        rows = (await self.session.execute(select(CallQualityAnalysis, Call.started_at).join(
            Call, Call.id == CallQualityAnalysis.call_id).where(
            CallQualityAnalysis.tenant_id == user.tenant_id, Call.tenant_id == user.tenant_id,
            Call.started_at >= start, Call.started_at < end,
        ).order_by(Call.started_at.desc()).limit(10))).all()
        return source("calls", {"sample_only": True, "items": [{
            "at": at.isoformat(), "status": a.status, "result": a.result,
            "score": a.score, "needs_review": a.needs_review,
            "summary": a.summary if self.settings.department_allow_conversation_text else None,
            "recommendations": a.recommendations if self.settings.department_allow_conversation_text else None,
        } for a, at in rows]}, max((a.updated_at for a, _ in rows), default=None),
            "Альтернативный поток аналитики звонков; не обозначает отдел продаж или должности. До 10 последних результатов. Пустой поток не означает отсутствие звонков в других источниках. Ошибка распознавания не доказывает ошибку сотрудника.")

    async def clinic_calls(self, user, run):
        start, end = self.bounds(run)
        rows = (await self.session.scalars(select(ClinicCallReport).where(
            ClinicCallReport.tenant_id == user.tenant_id,
            ClinicCallReport.received_at >= start, ClinicCallReport.received_at < end,
            ClinicCallReport.payload["status"].astext != "deleted",
        ).order_by(ClinicCallReport.received_at.desc()).limit(10))).all()
        items = []
        for row in rows:
            data = row.payload.get("result") or {}
            if not isinstance(data, dict):
                continue
            keys = ["score", "outcome"]
            if self.settings.department_allow_conversation_text:
                keys += ["intent", "summary", "recommendations"]
            items.append({"received_at": row.received_at.isoformat(),
                          **{k: data.get(k) for k in keys}})
        return source("clinic_calls", {"items": items, "sample_only": True},
            max((x.received_at for x in rows), default=None),
            "Отобрано по ДАТЕ ПОЛУЧЕНИЯ отчёта, не по дате звонка. До 10 отчётов. Относительные сроки в тексте разговора (например, «сегодня») нельзя относить к текущей дате без времени звонка.")

    async def department(self, user, run):
        rows = (await self.session.scalars(select(AgentRun).where(
            AgentRun.tenant_id == user.tenant_id, AgentRun.id != run.id,
            AgentRun.agent != "director", AgentRun.status == "completed",
            AgentRun.date_from == run.date_from, AgentRun.date_to == run.date_to,
        ).order_by(AgentRun.created_at.desc()).limit(10))).all()
        return source("department", department_digest(rows),
            note="Краткие выдержки последних отчётов каждого направления за тот же период; выводы ИИ, не первичные факты. Полные отчёты доступны отдельно.")
