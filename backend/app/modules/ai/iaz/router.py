"""HTTP surface for ИАЗ.

Three endpoints are for the clinic computer (secret in a header), the rest are
for the owner in the Revora interface (normal login).
"""
import secrets
from datetime import UTC, datetime
from hashlib import sha256
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy import select, func, or_, and_
from sqlalchemy.dialects.postgresql import insert
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db_session
from app.core.errors import AppError
from app.modules.ai.iaz.dependencies import AuthenticatedAgent
from app.modules.ai.iaz.models import IazAgentToken, ClinicCallReport
from app.modules.ai.iaz.schemas import (
    IazAck, IazClaimResponse, IazHeartbeatRequest, IazResultRequest,
    IazStatusResponse, IazTokenCreatedResponse, IazTokenCreateRequest, IazTokenResponse,
)
from app.modules.ai.iaz.service import IazService
from app.modules.auth.dependencies import CurrentUser
from app.modules.auth.models import UserRole
from app.modules.sales.models import Call

router = APIRouter(prefix="/iaz", tags=["iaz"])
Session = Annotated[AsyncSession, Depends(get_db_session)]

MANAGING_ROLES = {UserRole.OWNER, UserRole.MANAGER}


def _require_managing_role(user: CurrentUser) -> None:
    if user.role not in MANAGING_ROLES:
        raise AppError("IAZ_FORBIDDEN", "Only an owner or a manager may manage ИАЗ", 403)


class ClinicReportInput(BaseModel):
    local_id: str = Field(min_length=1, max_length=64, pattern=r'^[a-zA-Z0-9_-]+$')
    source_updated_at: datetime
    payload: dict


@router.post('/reports', response_model=IazAck)
async def receive_report(payload: ClinicReportInput, agent: AuthenticatedAgent, session: Session):
    """Idempotent retry-safe upload scoped to the agent's clinic."""
    import json
    if len(json.dumps(payload.payload, ensure_ascii=False).encode('utf-8')) > 1_000_000:
        raise AppError('IAZ_REPORT_TOO_LARGE', 'Report exceeds the size limit', 413)
    if payload.payload.get('id') != payload.local_id:
        raise AppError('IAZ_REPORT_ID', 'Report identifier does not match', 422)
    if payload.source_updated_at.tzinfo is None:
        raise AppError('IAZ_REPORT_DATE', 'Timestamp must include timezone', 422)
    stamp = payload.source_updated_at.astimezone(UTC).isoformat(timespec='microseconds')
    statement = insert(ClinicCallReport).values(tenant_id=agent.tenant_id, local_id=payload.local_id,
        payload=payload.payload, source_updated_at=stamp)
    statement = statement.on_conflict_do_update(
        index_elements=['tenant_id', 'local_id'],
        set_={'payload': statement.excluded.payload, 'source_updated_at': statement.excluded.source_updated_at,
              'received_at': func.now()},
        where=or_(ClinicCallReport.source_updated_at < statement.excluded.source_updated_at,
            and_(ClinicCallReport.source_updated_at == statement.excluded.source_updated_at,
                 or_(func.coalesce(ClinicCallReport.payload['status'].astext, '') != 'deleted',
                     statement.excluded.payload['status'].astext == 'deleted'))))
    await session.execute(statement)
    return IazAck(status='ok')


@router.get('/reports')
async def list_clinic_reports(user: CurrentUser, session: Session, offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=200)):
    _require_managing_role(user)
    rows = (await session.scalars(select(ClinicCallReport).where(ClinicCallReport.tenant_id == user.tenant_id,
            func.coalesce(ClinicCallReport.payload['status'].astext, '') != 'deleted')
            .order_by(ClinicCallReport.source_updated_at.desc(), ClinicCallReport.local_id.desc()).offset(offset).limit(limit + 1))).all()
    items = []
    for row in rows[:limit]:
        payload = row.payload
        result = payload.get('result') or {}
        comparison = result.get('comparison') or {}
        variants = comparison.get('variants') or {}
        summaries = {name: {key: report.get(key) for key in ('intent', 'outcome', 'score')}
                     for name, report in variants.items() if isinstance(report, dict)}
        summary = {key: result.get(key) for key in ('intent', 'outcome', 'score')}
        if comparison:
            summary['comparison'] = {'variants': summaries}
        items.append({key: payload.get(key) for key in ('id', 'title', 'operator', 'seconds', 'created_at', 'status')} | {'result': summary})
    return {'items': items, 'has_more': len(rows) > limit}


@router.get('/reports/{local_id}')
async def get_clinic_report(local_id: str, user: CurrentUser, session: Session):
    _require_managing_role(user)
    row = await session.get(ClinicCallReport, (user.tenant_id, local_id))
    if not row or row.payload.get('status') == 'deleted':
        raise AppError('IAZ_REPORT_NOT_FOUND', 'Report not found', 404)
    return row.payload


@router.get('/reports/{local_id}/audio')
async def clinic_report_audio(local_id: str, user: CurrentUser, session: Session):
    """Fetch a matched recording from Kcell only when a manager requests it."""
    _require_managing_role(user)
    row = await session.get(ClinicCallReport, (user.tenant_id, local_id))
    if not row or row.payload.get('status') == 'deleted':
        raise AppError('IAZ_REPORT_NOT_FOUND', 'Report not found', 404)
    external_id = row.payload.get('kcell_external_id')
    if not external_id or not isinstance(external_id, str):
        raise AppError('IAZ_AUDIO_UNAVAILABLE', 'Recording is only on the clinic computer', 404)
    call = await session.scalar(select(Call).where(Call.tenant_id == user.tenant_id, Call.external_id == external_id))
    if not call or not call.recording_url:
        raise AppError('IAZ_AUDIO_UNAVAILABLE', 'Recording is not connected to Revora', 404)
    from app.core.config import get_settings
    from app.modules.ai.call_quality.audio import RecordingLoader
    from app.modules.ai.call_quality.intelligence import CallIntelligenceError
    try:
        data, _, content_type = await RecordingLoader(get_settings()).load(call.recording_url)
    except CallIntelligenceError:
        raise AppError('IAZ_AUDIO_UNAVAILABLE', 'Recording is unavailable from Kcell', 502) from None
    return Response(content=data, media_type=content_type, headers={'Cache-Control': 'no-store'})


# ------------------------------------------------------------- agent endpoints

@router.get("/claim", response_model=IazClaimResponse | None)
async def claim_job(agent: AuthenticatedAgent, session: Session, response: Response):
    """Hand the clinic computer one call to transcribe, or say there is none."""
    service = IazService(session)
    job = await service.claim_next(agent.tenant_id, agent.name)
    if job is None:
        response.status_code = status.HTTP_204_NO_CONTENT
        return None

    call = await session.scalar(
        select(Call).where(Call.tenant_id == agent.tenant_id, Call.id == job.call_id)
    )
    return IazClaimResponse(
        job_id=job.id,
        call_id=job.call_id,
        recording_url=job.recording_url or "",
        direction=call.direction if call else None,
        duration_seconds=call.duration_seconds if call else None,
        started_at=call.started_at if call else None,
    )


@router.post("/result", response_model=IazAck)
async def submit_result(
    payload: IazResultRequest, agent: AuthenticatedAgent, session: Session
):
    """Take the transcript back, or record why there is none."""
    try:
        job = await IazService(session).accept_result(agent.tenant_id, payload)
    except LookupError as exc:
        raise AppError("IAZ_JOB_NOT_FOUND", "Job does not belong to this clinic", 404) from exc
    return IazAck(status=job.status)


@router.post("/heartbeat", response_model=IazAck)
async def heartbeat(
    payload: IazHeartbeatRequest, agent: AuthenticatedAgent, session: Session
):
    """Mark the clinic computer as alive, so its silence becomes visible."""
    await IazService(session).heartbeat(
        agent.tenant_id, payload.hostname, payload.version, payload.last_error
    )
    return IazAck(status="ok")


# ------------------------------------------------------------- interface endpoints

@router.get("/status", response_model=IazStatusResponse)
async def iaz_status(user: CurrentUser, session: Session):
    """What the owner sees: is transcription alive, and how deep is the queue."""
    return await IazService(session).status(user.tenant_id)


@router.get("/tokens", response_model=list[IazTokenResponse])
async def list_tokens(user: CurrentUser, session: Session):
    _require_managing_role(user)
    rows = (
        await session.scalars(
            select(IazAgentToken)
            .where(IazAgentToken.tenant_id == user.tenant_id)
            .order_by(IazAgentToken.created_at.desc())
        )
    ).all()
    return [IazTokenResponse.model_validate(row) for row in rows]


@router.post("/tokens", response_model=IazTokenCreatedResponse, status_code=201)
async def create_token(
    payload: IazTokenCreateRequest, user: CurrentUser, session: Session
):
    """Issue a secret for one clinic computer. Shown once and never again."""
    _require_managing_role(user)
    secret = secrets.token_urlsafe(32)
    token = IazAgentToken(
        tenant_id=user.tenant_id,
        name=payload.name.strip(),
        token_hash=sha256(secret.encode("utf-8")).hexdigest(),
        is_active=True,
        created_by_id=user.id,
    )
    session.add(token)
    await session.flush()
    return IazTokenCreatedResponse(id=token.id, name=token.name, secret=secret)


@router.delete("/tokens/{token_id}", response_model=IazAck)
async def revoke_token(token_id: UUID, user: CurrentUser, session: Session):
    _require_managing_role(user)
    token = await session.scalar(
        select(IazAgentToken).where(
            IazAgentToken.tenant_id == user.tenant_id, IazAgentToken.id == token_id
        )
    )
    if token is None:
        raise AppError("IAZ_TOKEN_NOT_FOUND", "Token not found", 404)
    token.is_active = False
    token.revoked_at = datetime.now(UTC)
    return IazAck(status="revoked")
