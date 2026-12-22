import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from app.core.config import Settings
from app.modules.ai.call_quality.audio import RecordingLoader
from app.modules.ai.call_quality.intelligence import (
    CallIntelligenceError,
    CallReport,
    DiarizedTranscript,
    GroqCallIntelligenceClient,
    OpenAICallIntelligenceClient,
    TranscriptSegment,
)
from app.modules.ai.call_quality.models import CallQualityAnalysis
from app.modules.ai.call_quality.pipeline import CallQualityPipeline
from app.modules.ai.call_quality.router import _call_intelligence_app_error


def rule_payload() -> dict:
    return {
        "criteria": [
            {"name": "Приветствие", "weight": 25},
            {"name": "Запись", "weight": 75},
        ]
    }


def report_payload(*, score: int | None = 91, confidence: float = 0.9) -> dict:
    return {
        "result": "success",
        "score": score,
        "score_reason": "Потребность выявлена, время предложено.",
        "summary": "Оператор выявил потребность и предложил запись.",
        "operator_speaker": "A",
        "customer_speaker": "B",
        "languages": ["ru", "kk"],
        "mixed_language": True,
        "confidence": confidence,
        "needs_review": False,
        "criteria_scores": [
            {"name": "Приветствие", "score": 80, "explanation": "Разговор начат корректно."},
            {"name": "Запись", "score": 100, "explanation": "Предложено конкретное время."},
        ],
        "strengths": ["Выявил потребность"],
        "loss_reasons": [],
        "recommendations": ["Не перебивать клиента"],
        "flags": {
            "operator_interrupted_customer": False,
            "appointment_not_offered": False,
            "price_without_explanation": False,
            "possible_conflict": False,
            "personal_data_spoken": False,
        },
        "evidence": [{
            "criterion": "Запись",
            "timestamp_from": 5.0,
            "timestamp_to": 7.5,
            "description": "Оператор предложил конкретное время.",
        }],
    }


def diarized_transcript(*, unknown: bool = False) -> DiarizedTranscript:
    return DiarizedTranscript(
        duration=12.0,
        segments=[
            TranscriptSegment(
                speaker="UNKNOWN" if unknown else "A",
                start=0,
                end=4,
                text="Клиника, здравствуйте",
            ),
            TranscriptSegment(
                speaker="UNKNOWN" if unknown else "B",
                start=4,
                end=8,
                text="Ертең запись бар ма?",
            ),
        ],
    )


@pytest.mark.asyncio
async def test_openai_call_client_uses_diarization_and_structured_private_report() -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/audio/transcriptions"):
            assert b"diarized_json" in request.content
            assert b"chunking_strategy" in request.content and b"auto" in request.content
            return httpx.Response(200, json={
                "duration": 12.0,
                "segments": [
                    {"speaker": "A", "start": 0, "end": 4, "text": "Клиника, здравствуйте"},
                    {"speaker": "B", "start": 4, "end": 8, "text": "Ертең запись бар ма?"},
                ],
            })
        body = json.loads(request.content)
        assert body["store"] is False
        assert body["text"]["format"]["type"] == "json_schema"
        scores = body["text"]["format"]["schema"]["properties"]["criteria_scores"]
        assert scores["items"]["properties"]["name"]["enum"] == [
            "Приветствие",
            "Запись",
        ]
        assert "minItems" not in scores and "maxItems" not in scores
        return httpx.Response(200, json={
            "output": [{
                "type": "message",
                "content": [{"type": "output_text", "text": json.dumps(report_payload(), ensure_ascii=False)}],
            }]
        })

    client = OpenAICallIntelligenceClient(
        api_key="test-key",
        base_url="https://api.openai.test/v1",
        transcription_model="gpt-4o-transcribe-diarize",
        analysis_model="test-analysis",
        timeout_seconds=10,
        transport=httpx.MockTransport(handler),
    )
    transcript = await client.transcribe(
        b"fake-mp3", filename="test.mp3", content_type="audio/mpeg"
    )
    report = await client.analyze(transcript, rule_payload())
    assert transcript.segments[1].text == "Ертең запись бар ма?"
    assert report.mixed_language is True and report.languages == ["ru", "kk"]
    assert len(requests) == 2


@pytest.mark.asyncio
async def test_groq_call_client_uses_whisper_and_structured_private_report() -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/audio/transcriptions"):
            assert b"verbose_json" in request.content
            assert b"whisper-large-v3-turbo" in request.content
            return httpx.Response(200, json={
                "duration": 12.0,
                "segments": [
                    {"start": 0, "end": 4, "text": "Клиника, здравствуйте"},
                    {"start": 4, "end": 8, "text": "Ертең жазылуға бола ма?"},
                ],
            })
        body = json.loads(request.content)
        assert request.url.path.endswith("/chat/completions")
        assert body["model"] == "openai/gpt-oss-20b"
        assert body["response_format"]["type"] == "json_schema"
        scores = body["response_format"]["json_schema"]["schema"]["properties"]["criteria_scores"]
        assert scores["items"]["properties"]["name"]["enum"] == [
            "Приветствие",
            "Запись",
        ]
        return httpx.Response(200, json={
            "choices": [{
                "message": {
                    "content": json.dumps(report_payload(), ensure_ascii=False)
                }
            }]
        })

    client = GroqCallIntelligenceClient(
        api_key="test-key",
        base_url="https://api.groq.test/openai/v1",
        transcription_model="whisper-large-v3-turbo",
        analysis_model="openai/gpt-oss-20b",
        timeout_seconds=10,
        transport=httpx.MockTransport(handler),
    )
    transcript = await client.transcribe(
        b"fake-mp3", filename="test.mp3", content_type="audio/mpeg"
    )
    report = await client.analyze(transcript, rule_payload())
    assert transcript.segments[0].speaker == "UNKNOWN"
    assert transcript.segments[1].text == "Ертең жазылуға бола ма?"
    assert report.mixed_language is True
    assert len(requests) == 2


def test_pipeline_uses_openai_when_diarization_is_selected() -> None:
    """Groq Whisper не разделяет голоса: он возвращает сплошной текст, все
    говорящие помечаются UNKNOWN, и роли определить нечем. Разбор без
    ролей не может поставить оценку. Поэтому для достоверной оценки клиника
    должна явно выбрать OpenAI-транскрипцию с diarization."""
    settings = Settings(
        _env_file=None,
        app_env="test",
        openai_api_key="openai-test-key",
        call_ai_provider="openai",
        call_transcription_model="gpt-4o-transcribe-diarize",
    )
    pipeline = CallQualityPipeline(SimpleNamespace(), settings)
    assert isinstance(pipeline.transcription_client, OpenAICallIntelligenceClient)
    assert isinstance(pipeline.analysis_client, OpenAICallIntelligenceClient)
    assert settings.call_transcription_model == "gpt-4o-transcribe-diarize"


def test_groq_remains_selectable_by_configuration() -> None:
    """Код Groq живой и покрыт тестами — переключение остаётся рабочим."""
    settings = Settings(
        _env_file=None,
        app_env="test",
        groq_api_key="groq-test-key",
        call_ai_provider="groq",
    )
    pipeline = CallQualityPipeline(SimpleNamespace(), settings)
    assert isinstance(pipeline.transcription_client, GroqCallIntelligenceClient)
    assert isinstance(pipeline.analysis_client, GroqCallIntelligenceClient)


def test_pipeline_supports_openai_diarization_with_groq_analysis() -> None:
    settings = Settings(
        _env_file=None,
        app_env="test",
        openai_api_key="openai-test-key",
        groq_api_key="groq-test-key",
        call_transcription_provider="openai",
        call_analysis_provider="groq",
        call_transcription_model="gpt-4o-transcribe-diarize",
    )
    pipeline = CallQualityPipeline(SimpleNamespace(), settings)
    assert isinstance(pipeline.transcription_client, OpenAICallIntelligenceClient)
    assert isinstance(pipeline.analysis_client, GroqCallIntelligenceClient)


@pytest.mark.asyncio
async def test_groq_call_client_maps_free_tier_limit_to_retryable_error() -> None:
    async def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": {"message": "rate limit"}})

    client = GroqCallIntelligenceClient(
        api_key="test-key",
        base_url="https://api.groq.test/openai/v1",
        transcription_model="whisper-large-v3-turbo",
        analysis_model="openai/gpt-oss-20b",
        timeout_seconds=10,
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(CallIntelligenceError) as error:
        await client.transcribe(
            b"fake-mp3", filename="test.mp3", content_type="audio/mpeg"
        )
    assert error.value.code == "TRANSCRIPTION_RATE_LIMIT"
    assert error.value.retryable is True


@pytest.mark.asyncio
async def test_groq_call_client_requires_its_own_api_key() -> None:
    client = GroqCallIntelligenceClient(
        api_key="",
        base_url="https://api.groq.test/openai/v1",
        transcription_model="whisper-large-v3-turbo",
        analysis_model="openai/gpt-oss-20b",
        timeout_seconds=10,
    )
    with pytest.raises(CallIntelligenceError) as error:
        await client.transcribe(
            b"fake-mp3", filename="test.mp3", content_type="audio/mpeg"
        )
    assert error.value.code == "AI_NOT_CONFIGURED"
    assert "GROQ_API_KEY" in str(error.value)


def test_pipeline_recomputes_weighted_score_and_marks_low_confidence_for_review() -> None:
    settings = Settings(_env_file=None, app_env="test")
    pipeline = CallQualityPipeline(
        SimpleNamespace(), settings, loader=SimpleNamespace(), client=SimpleNamespace()
    )
    analysis = SimpleNamespace()
    rules = SimpleNamespace(criteria=[
        {"name": "Приветствие", "weight": 25},
        {"name": "Запись", "weight": 75},
    ])
    report = CallReport.model_validate(report_payload(score=1, confidence=0.5))
    pipeline._validate_and_apply(analysis, report, rules, diarized_transcript())
    assert analysis.score == 95
    assert analysis.status == "needs_review"
    assert analysis.needs_review is True
    assert analysis.criteria_scores[1]["weight"] == 75


def test_pipeline_requires_review_when_diarization_is_unknown() -> None:
    settings = Settings(_env_file=None, app_env="test")
    pipeline = CallQualityPipeline(
        SimpleNamespace(), settings, loader=SimpleNamespace(), client=SimpleNamespace()
    )
    analysis = SimpleNamespace()
    rules = SimpleNamespace(criteria=[
        {"name": "Приветствие", "weight": 25},
        {"name": "Запись", "weight": 75},
    ])
    report = CallReport.model_validate(report_payload())
    pipeline._validate_and_apply(
        analysis, report, rules, diarized_transcript(unknown=True)
    )
    assert analysis.status == "needs_review"
    assert analysis.needs_review is True
    # Главное здесь: оценки нет. Раньше в этом месте оказывалось число,
    # посчитанное по критериям, но приписанное неизвестно кому, и оно
    # уходило в средние по сотрудникам наравне с достоверными.
    assert analysis.score is None
    assert analysis.roles_resolved is False
    assert "администратор" in analysis.score_reason


def test_a_refused_score_is_never_replaced_by_zero() -> None:
    """Ноль читается как заслуженная двойка. Отсутствие оценки должно
    оставаться отсутствием на всём пути до базы."""
    settings = Settings(_env_file=None, app_env="test")
    pipeline = CallQualityPipeline(
        SimpleNamespace(), settings, loader=SimpleNamespace(), client=SimpleNamespace()
    )
    analysis = SimpleNamespace()
    rules = SimpleNamespace(criteria=[{"name": "Приветствие", "weight": 100}])
    payload = report_payload()
    payload["criteria_scores"] = [
        {"name": "Приветствие", "score": 90, "explanation": "норм"}
    ]
    report = CallReport.model_validate(payload)

    pipeline._validate_and_apply(
        analysis, report, rules, diarized_transcript(unknown=True)
    )

    assert analysis.score is not 0  # noqa: F632 — именно тождество, не равенство
    assert analysis.score is None


def test_the_engine_version_is_recorded_with_every_analysis() -> None:
    """Разборы до v2 ставили оценку всегда. Складывать их в одну выборку
    с новыми нельзя, поэтому версия пишется рядом с каждым."""
    settings = Settings(_env_file=None, app_env="test")
    pipeline = CallQualityPipeline(
        SimpleNamespace(), settings, loader=SimpleNamespace(), client=SimpleNamespace()
    )
    analysis = SimpleNamespace()
    rules = SimpleNamespace(criteria=[
        {"name": "Приветствие", "weight": 25},
        {"name": "Запись", "weight": 75},
    ])

    pipeline._validate_and_apply(
        analysis, CallReport.model_validate(report_payload()), rules,
        diarized_transcript(),
    )

    assert analysis.engine_version == "v2"


def test_a_model_may_return_a_null_score_without_breaking_validation() -> None:
    """Схема обязана разрешать null, иначе модель вынуждена назвать число
    даже там, где оценивать нечего — и назовёт."""
    report = CallReport.model_validate(report_payload(score=None))

    assert report.score is None


def test_the_schema_allows_the_model_to_refuse_a_score() -> None:
    from app.modules.ai.call_quality.intelligence import report_schema_for

    schema = report_schema_for(rule_payload())

    assert schema["properties"]["score"]["type"] == ["integer", "null"]
    assert "score_reason" in schema["required"]


def test_loss_map_signal_contract_defaults_to_safe_manual_state() -> None:
    from app.modules.ai.call_quality.intelligence import REPORT_SCHEMA

    payload = report_payload()
    payload.pop("loss_map_signals", None)

    report = CallReport.model_validate(payload)

    assert report.loss_map_signals.eligible is False
    assert report.loss_map_signals.contact_outcome == "unknown"
    assert "loss_map_signals" in REPORT_SCHEMA["required"]


def test_loss_map_signals_reject_text_and_unconfirmed_booking() -> None:
    from pydantic import ValidationError
    from app.modules.ai.call_quality.intelligence import LossMapSignals

    signals = LossMapSignals.model_validate({
        "eligible": True, "reason": "clear", "confidence": 0.8,
        "appointment_status": "accepted", "appointment_offered": True,
        "specific_time_accepted": False,
    })
    assert signals.appointment_status == "unknown"
    with pytest.raises(ValidationError):
        LossMapSignals.model_validate({"reason": "Patient has a diagnosis"})
    with pytest.raises(ValidationError):
        LossMapSignals.model_validate({"evidence": [{"signal": "intent", "timestamp_from": 2,
            "timestamp_to": 3, "description": "Quoted patient speech"}]})


def test_loss_map_signals_fail_closed_below_confidence_threshold() -> None:
    from app.modules.ai.call_quality.intelligence import LossMapSignals

    signals = LossMapSignals.model_validate({
        "eligible": True, "reason": "clear", "confidence": 0.54,
        "next_action": "call_back",
    })
    assert signals.eligible is False
    assert signals.next_action == "manual_review"


def test_recovery_action_fields_require_evidence_and_use_fixed_codes() -> None:
    from pydantic import ValidationError
    from app.modules.ai.call_quality.intelligence import LossMapSignals, REPORT_SCHEMA

    payload = {
        "eligible": True, "reason": "clear", "confidence": 0.8,
        "loss_reason_category": "price", "promise": "call_back",
        "action_owner_role": "operator", "action_due_at": "2026-12-22T14:30",
    }
    unsupported = LossMapSignals.model_validate(payload)
    assert unsupported.eligible is False
    assert unsupported.reason == "insufficient_evidence"
    assert unsupported.next_action == "manual_review"

    payload["evidence"] = [
        {"signal": signal, "timestamp_from": 1, "timestamp_to": 2}
        for signal in ("loss_reason", "promise", "action_due")
    ]
    supported = LossMapSignals.model_validate(payload)
    assert supported.eligible is True
    assert supported.action_due_at == "2026-12-22T14:30"
    assert set(("loss_reason_category", "promise", "action_owner_role", "action_due_at")) <= set(
        REPORT_SCHEMA["properties"]["loss_map_signals"]["required"]
    )
    with pytest.raises(ValidationError):
        LossMapSignals.model_validate({"action_due_at": "tomorrow"})
    with pytest.raises(ValidationError):
        LossMapSignals.model_validate({"action_owner_role": "Anna"})


def test_pipeline_requires_review_when_speaker_roles_conflict() -> None:
    settings = Settings(_env_file=None, app_env="test")
    pipeline = CallQualityPipeline(
        SimpleNamespace(), settings, loader=SimpleNamespace(), client=SimpleNamespace()
    )
    analysis = SimpleNamespace()
    rules = SimpleNamespace(criteria=[
        {"name": "Приветствие", "weight": 25},
        {"name": "Запись", "weight": 75},
    ])
    payload = report_payload()
    payload["customer_speaker"] = payload["operator_speaker"]
    report = CallReport.model_validate(payload)
    pipeline._validate_and_apply(analysis, report, rules, diarized_transcript())
    assert analysis.status == "needs_review"
    assert analysis.needs_review is True


@pytest.mark.asyncio
async def test_lab_run_returns_transcript_without_persisting_it() -> None:
    class Session:
        async def execute(self, *_args, **_kwargs) -> None:
            return None

    class Client:
        async def transcribe(self, *_args, **_kwargs) -> DiarizedTranscript:
            return diarized_transcript()

        async def analyze(self, *_args, **_kwargs) -> CallReport:
            return CallReport.model_validate(report_payload())

    rules = SimpleNamespace(
        name="Стандарт",
        success_definition="Запись подтверждена",
        partial_success_definition="Есть следующий шаг",
        loss_definition="Нет записи",
        criteria=[
            {"name": "Приветствие", "weight": 25},
            {"name": "Запись", "weight": 75},
        ],
        loss_reasons=[],
    )
    pipeline = CallQualityPipeline(Session(), Settings(_env_file=None, app_env="test"), client=Client())
    transcript, report, verdict = await pipeline.run_lab_audio(
        uuid4(),
        b"audio",
        filename="test.mp3",
        content_type="audio/mpeg",
        rules=rules,
    )
    assert transcript.segments[0].text == "Клиника, здравствуйте"
    assert report.operator_speaker == "A"
    assert verdict.score == 95
    assert verdict.roles_resolved is True
    assert verdict.needs_review is False
    assert "transcript" not in CallQualityAnalysis.__table__.columns


def test_call_analysis_table_cannot_store_transcript() -> None:
    assert "transcript" not in CallQualityAnalysis.__table__.columns


@pytest.mark.asyncio
async def test_recording_loader_rejects_private_network_url() -> None:
    loader = RecordingLoader(Settings(_env_file=None, app_env="test"))
    with pytest.raises(CallIntelligenceError) as error:
        await loader.load("https://127.0.0.1/private.mp3")
    assert error.value.code == "RECORDING_URL_FORBIDDEN"


def test_report_rejects_out_of_schema_transcript_field() -> None:
    payload = report_payload()
    payload["transcript"] = "Полный текст не должен сохраняться"
    with pytest.raises(Exception):
        CallReport.model_validate(payload)


def test_lab_returns_actionable_error_when_openai_is_not_configured() -> None:
    error = _call_intelligence_app_error(
        CallIntelligenceError("AI_NOT_CONFIGURED", "OPENAI_API_KEY is not configured", retryable=False)
    )
    assert error.status_code == 503
    assert "OpenAI" in error.message


# --- три блока, которые видит владелец -----------------------------------


def test_lab_stages_name_the_step_that_did_not_work() -> None:
    """Владелец должен видеть, какой шаг не вышел, не открывая логи."""
    from app.modules.ai.call_quality.merge import utterances_from_segments, SpeakerSegment
    from app.modules.ai.call_quality.pipeline import NO_ROLES_REASON, Verdict
    from app.modules.ai.call_quality.router import _lab_stages

    transcript = diarized_transcript(unknown=True)
    utterances = utterances_from_segments(
        [SpeakerSegment(i.speaker, i.start, i.end) for i in transcript.segments],
        [i.text for i in transcript.segments],
    )
    stages = _lab_stages(
        transcript,
        utterances,
        Verdict(score=None, needs_review=True, roles_resolved=False,
                score_reason=NO_ROLES_REASON),
    )

    by_name = {item.name: item for item in stages}
    assert by_name["Расшифровка"].ok is True
    assert by_name["Разделение голосов"].ok is False
    assert "расшифровка выше" in by_name["Разделение голосов"].detail
    assert by_name["Оценка администратора"].ok is False
    # Расшифровка остаётся полезной сама по себе — конвейер не считается
    # провалившимся целиком из-за одного звена.
    assert by_name["Сборка реплик"].ok is True


def test_lab_stages_are_all_green_when_everything_worked() -> None:
    from app.modules.ai.call_quality.merge import utterances_from_segments, SpeakerSegment
    from app.modules.ai.call_quality.pipeline import Verdict
    from app.modules.ai.call_quality.router import _lab_stages

    transcript = diarized_transcript()
    utterances = utterances_from_segments(
        [SpeakerSegment(i.speaker, i.start, i.end) for i in transcript.segments],
        [i.text for i in transcript.segments],
    )
    stages = _lab_stages(
        transcript,
        utterances,
        Verdict(score=95, needs_review=False, roles_resolved=True, score_reason="ок"),
    )

    assert all(item.ok for item in stages)
    assert "говорящих: 2" in stages[1].detail
