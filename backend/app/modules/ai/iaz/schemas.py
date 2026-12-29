"""Request and response shapes for the ИАЗ endpoints."""
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


# --------------------------------------------------------------- agent side

class IazClaimResponse(BaseModel):
    """One unit of work handed to the clinic computer."""

    job_id: UUID
    call_id: UUID
    recording_url: str
    direction: str | None = None
    duration_seconds: int | None = None
    started_at: datetime | None = None


class IazSegment(BaseModel):
    """A slice of speech between two pauses, with its position in the recording."""

    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)
    text: str = Field(max_length=20_000)
    speaker: str | None = Field(default=None, max_length=80)


class IazResultRequest(BaseModel):
    job_id: UUID
    text: str | None = Field(default=None, max_length=200_000)
    segments: list[IazSegment] = Field(default_factory=list, max_length=2000)
    engine: str | None = Field(default=None, max_length=50)
    engine_version: str | None = Field(default=None, max_length=20)
    processing_seconds: float | None = Field(default=None, ge=0)
    audio_seconds: float | None = Field(default=None, ge=0)
    error_code: str | None = Field(default=None, max_length=100)
    error_message: str | None = Field(default=None, max_length=500)


class IazHeartbeatRequest(BaseModel):
    hostname: str = Field(max_length=200)
    version: str | None = Field(default=None, max_length=20)
    last_error: str | None = Field(default=None, max_length=500)


class IazAck(BaseModel):
    status: str


# --------------------------------------------------------------- interface side

class IazAgentStatus(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    hostname: str
    version: str | None
    last_seen_at: datetime
    seconds_since_seen: int
    state: str          # online | stale | offline
    jobs_done: int
    last_error: str | None


class IazStatusResponse(BaseModel):
    """What the owner sees on the settings page."""

    agents: list[IazAgentStatus]
    overall: str        # online | stale | offline | never_connected
    queued: int
    claimed: int
    done_today: int
    failed_today: int
    oldest_queued_minutes: int | None


class IazTokenResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    is_active: bool
    created_at: datetime
    last_used_at: datetime | None


class IazTokenCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=150)


class IazTokenCreatedResponse(BaseModel):
    """The secret itself is returned exactly once, at creation."""

    id: UUID
    name: str
    secret: str
