import asyncio
from datetime import date
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from app.core.config import Settings
from app.core.errors import AppError
from app.modules.agents.contracts import AGENTS, SCHEDULED_AGENTS, RunRequest
from app.modules.agents.runtime import INSTRUCTIONS, analyze, payload_for, require_owner, reserve, validate_report
from app.modules.agents.sources import bounded, source, marketing_evidence, department_digest, clean_text
from app.modules.auth.models import UserRole


SOURCES = [{"id": "marketing", "payload": {"spend": 120}, "data_as_of": None}]


@pytest.mark.parametrize("value", ["+7 (701) 123-45-67", "87011234567", "+7 (7021) 529747",
    "sk-abcdefghijklmnopqrst", "Bearer abcdefghijklmnop", "password=private-value",
    "токен: private-value", "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZ_abcdefghijk"])
def test_conversation_identifiers_and_secrets_are_removed(value):
    assert value not in clean_text("Разговор: " + value)


def test_redaction_precedes_length_limit():
    result = bounded("а" * 995 + "+77011234567")
    assert "+7701" not in result


def test_marketing_uses_measurements_not_upstream_advice():
    original = {"leads": 0, "conversations_started": 3, "purchases": 0,
                "recommendations": [{"action": "pause"}], "alerts": ["bad"]}
    result = marketing_evidence(original)
    assert "recommendations" not in result and "alerts" not in result
    assert result["conversations_started"] == 3
    assert len(result["interpretation_limits"]) == 5
    assert "recommendations" in original


def test_director_digest_fits_and_deduplicates():
    from datetime import datetime, UTC
    rows = [SimpleNamespace(agent=key, date_from=date(2026, 12, 1),
        date_to=date(2026, 12, 11), created_at=datetime.now(UTC),
        report={"summary": "Я" * 3000, "limitations": ["Я" * 3000] * 8,
                "findings": [{"title": "Я" * 1000, "proposed_action": "Я" * 1000}] * 8})
        for key in ["marketing", "sales", "calls", "whatsapp", "data_quality", "sales"]]
    digest = department_digest(rows)
    assert len(digest["reports"]) == 5
    assert "available_but_too_large" not in source("department", digest)["payload"]
    assert len(json.dumps(digest, ensure_ascii=False).encode()) < 11000


def report(ref="marketing"):
    return {"summary": "Нужна проверка качества обращений", "limitations": ["Нет данных об оплатах"],
        "findings": [{"title": "Проверить рекламу", "observation": "Расход есть",
            "source_ids": [ref], "confidence": "low", "proposed_action": "Сверить обращения",
            "success_check": "Подтверждена связь обращения и записи"}]}


def test_roles_and_periods():
    assert len(AGENTS) == 6
    assert SCHEDULED_AGENTS == ("data_quality", "marketing", "sales", "calls", "director")
    assert "whatsapp" not in SCHEDULED_AGENTS
    assert "Пустой calls" in INSTRUCTIONS
    assert "«сегодня»" in INSTRUCTIONS
    for role in [UserRole.MANAGER, UserRole.ADMINISTRATOR, UserRole.SALES_MANAGER]:
        with pytest.raises(AppError):
            require_owner(SimpleNamespace(is_active=True, role=role))
    require_owner(SimpleNamespace(is_active=True, role=UserRole.OWNER))
    with pytest.raises(ValueError):
        RunRequest(agent="sales", date_from="2026-02-01", date_to="2026-01-01", request_id=uuid4())
    with pytest.raises(ValueError):
        RunRequest(agent="unknown", date_from="2026-01-01", date_to="2026-01-02", request_id=uuid4())


def test_citations_must_reference_available_sources():
    assert validate_report(json.dumps(report()), SOURCES)["findings"]
    with pytest.raises(ValueError):
        validate_report(json.dumps(report("invented")), SOURCES)
    with pytest.raises(ValueError):
        validate_report(json.dumps(report()), [{"id": "marketing", "payload": {"unavailable": True}}])
    invalid = report()
    invalid["execute_sql"] = "DELETE"
    with pytest.raises(ValueError):
        validate_report(json.dumps(invalid), SOURCES)


def test_payload_size_and_redaction():
    with pytest.raises(AppError):
        payload_for("marketing", [{"text": "a"*40000}])
    result = source("test", {"phone": "+77011234567", "api_token": "hidden",
        "items": list(range(100)), "nested": {"password": "hidden"}})
    data = json.dumps(result)
    assert "77011234567" not in data and "hidden" not in data
    assert result["payload"]["items"][-1] == {"omitted_items": 90}
    assert bounded("Bearer abcdef") == "[SECRET]"


def test_budget_boundary():
    class Session:
        async def execute(self, *args): pass
        async def scalar(self, *args): return 99800
    async def run():
        job = SimpleNamespace()
        assert await reserve(Session(), uuid4(), job, "2026-12", 100000)
        assert job.reserved_kzt == 200
        assert not await reserve(Session(), uuid4(), job, "2026-12", 99999)
    asyncio.run(run())


def test_model_call_is_bounded_read_only_and_validated():
    captured = []
    def respond(request):
        body = json.loads(request.content)
        captured.append(body)
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
            "message": {"content": json.dumps(report())}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 60}})
    async def run():
        result, usage = await analyze(Settings(openai_api_key="test"), "marketing", SOURCES,
                                      httpx.MockTransport(respond))
        assert result["summary"] and usage["prompt_tokens"] == 100
    asyncio.run(run())
    assert captured[0]["store"] is False
    assert "tools" not in captured[0]
    assert captured[0]["max_tokens"] == 3000


@pytest.mark.parametrize("status", [401, 429, 500])
def test_provider_error_is_safe_and_not_retried(status):
    calls = []
    def respond(request):
        calls.append(request)
        return httpx.Response(status, text="private provider body")
    async def run():
        with pytest.raises(AppError) as error:
            await analyze(Settings(openai_api_key="test"), "marketing", SOURCES, httpx.MockTransport(respond))
        assert "private" not in str(error.value)
    asyncio.run(run())
    assert len(calls) == 1


def test_truncated_response_rejected():
    def respond(request):
        return httpx.Response(200, json={"choices": [{"finish_reason": "length",
            "message": {"content": json.dumps(report())}}]})
    async def run():
        with pytest.raises(ValueError):
            await analyze(Settings(openai_api_key="test"), "marketing", SOURCES, httpx.MockTransport(respond))
    asyncio.run(run())


def test_api_schema_imports():
    from app.main import create_app
    schema = create_app().openapi()
    assert "/api/v1/agents/runs" in schema["paths"]
    assert "/api/v1/agents/schedule" in schema["paths"]
