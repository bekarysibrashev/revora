"""API contracts for versioned call quality rules."""
from datetime import date, datetime
from uuid import UUID
from pydantic import BaseModel, Field


class CriterionRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    weight: int = Field(ge=1, le=100)
    description: str = Field(min_length=2, max_length=500)


class RuleSetRequest(BaseModel):
    name: str = Field(min_length=2, max_length=150)
    success_definition: str = Field(min_length=5, max_length=3000)
    partial_success_definition: str = Field(min_length=5, max_length=3000)
    loss_definition: str = Field(min_length=5, max_length=3000)
    criteria: list[CriterionRequest] = Field(min_length=1, max_length=20)
    loss_reasons: list[str] = Field(min_length=1, max_length=50)


class RuleSetResponse(RuleSetRequest):
    id: UUID
    version: int
    is_active: bool
    created_at: datetime


class CallQualityStatusResponse(BaseModel):
    rule_set: RuleSetResponse | None
    calls_received: int
    analyses_ready: int
    integration_status: str
    queued: int = 0
    processing: int = 0
    needs_review: int = 0
    failed: int = 0
    loss_cases_matched: int = 0


class CallQualityDiagnosticsResponse(BaseModel):
    calls_received: int
    analyses_ready: int
    queued: int
    processing: int
    needs_review: int
    failed: int
    loss_cases_matched: int
    transcription_provider: str
    analysis_provider: str
    provider_configured: bool
    embedded_worker_enabled: bool
    embedded_worker_running: bool
    worker_last_heartbeat_at: datetime | None


class CallListItem(BaseModel):
    id: UUID
    started_at: datetime
    direction: str
    employee: str | None
    phone_masked: str | None
    phone_number: str | None = None
    duration_seconds: int | None
    outcome: str | None
    recording_url: str | None
    analysis_status: str | None
    score: int | None
    result: str | None = None
    summary: str | None = None
    needs_review: bool = False
    error_code: str | None = None


class CallListResponse(BaseModel):
    items: list[CallListItem]
    total: int
    page: int
    page_size: int
    pages: int
    available_extensions: list[str]
    available_directions: list[str]
    available_outcomes: list[str]


class CallerContactItem(BaseModel):
    phone_number: str
    call_count: int
    qualified_calls: int
    first_call_at: datetime
    last_call_at: datetime
    first_call_duration_seconds: int | None
    total_duration_seconds: int
    last_outcome: str | None
    extensions: list[str]
    contact_type: str


class CallerContactSummary(BaseModel):
    unique_contacts: int
    first_only: int
    repeat_contacts: int
    total_calls: int
    qualified_calls: int


class CallerContactListResponse(BaseModel):
    items: list[CallerContactItem]
    summary: CallerContactSummary
    total: int
    page: int
    page_size: int
    pages: int


class EvidenceResponse(BaseModel):
    criterion: str
    timestamp_from: float
    timestamp_to: float
    description: str


class CallAnalysisResponse(BaseModel):
    id: UUID
    call_id: UUID
    # Relative to the API v1 prefix; remains valid when the recording expires.
    source_call_path: str
    status: str
    result: str | None
    # None — «оценка не поставлена», причина в score_reason. Клиент обязан
    # показать это словами: ноль на этом месте читается как двойка.
    score: int | None
    score_reason: str | None = None
    roles_resolved: bool | None = None
    engine_version: str | None = None
    summary: str | None
    criteria_scores: list[dict]
    strengths: list[str]
    loss_reasons: list[str]
    recommendations: list[str]
    flags: dict[str, bool]
    evidence: list[EvidenceResponse]
    loss_map_signals: dict[str, object] | None = None
    languages: list[str]
    mixed_language: bool | None
    confidence: float | None
    needs_review: bool
    attempt_count: int
    error_code: str | None
    model_version: str | None
    completed_at: datetime | None


class ManualTestResponse(BaseModel):
    call_id: UUID
    analysis_id: UUID
    status: str


class CallLabSegment(BaseModel):
    """A transcript segment returned once to the owner, never persisted."""

    start: float
    end: float
    speaker: str
    role: str
    text: str


class CallLabSpeakerStat(BaseModel):
    """Сколько говорил каждый — подсказка, а не доказательство ролей."""

    seconds: float
    words: float
    utterances: float
    share: float


class CallLabStage(BaseModel):
    """Один шаг конвейера: что вышло, а что нет и почему.

    Нужен, чтобы владелец видел, какой именно шаг не отработал, не
    открывая логи. Конвейер не падает целиком из-за одного звена —
    частичный результат полезен, поэтому он возвращается вместе с
    причиной, по которой остальное не вышло.
    """

    name: str
    ok: bool
    detail: str = ""


class CallLabResponse(BaseModel):
    """Ephemeral result of a manually uploaded recording."""

    status: str
    duration_seconds: float
    operator_speaker: str
    customer_speaker: str
    confidence: float
    needs_review: bool
    languages: list[str]
    mixed_language: bool
    summary: str
    transcript: list[CallLabSegment]
    # Блок 1: сплошной текст. Полезен сам по себе, даже когда разделение
    # голосов не вышло.
    raw_transcript: str = ""
    # Блок 2: реплики одной строкой, с таймкодами и говорящими. Тот же
    # формат, что и в эталонном прототипе.
    dialogue: str = ""
    speaker_stats: dict[str, CallLabSpeakerStat] = {}
    diarization_available: bool = True
    # Блок 3: оценка. None означает «не поставлена», причина рядом.
    score: int | None = None
    score_reason: str = ""
    roles_resolved: bool = False
    stages: list[CallLabStage] = []


class OperatorPerformanceItem(BaseModel):
    employee: str
    calls_analyzed: int
    # Сколько из них получили оценку. Среднее считается только по ним,
    # поэтому без этого числа «4.8 по 30 звонкам» ничего не значит.
    scored_calls: int = 0
    average_score: float
    successful_calls: int
    success_rate: float
    needs_review: int


class OperatorPerformanceResponse(BaseModel):
    date_from: date | None
    date_to: date | None
    items: list[OperatorPerformanceItem]
