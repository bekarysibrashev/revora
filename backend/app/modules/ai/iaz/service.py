"""Work queue for ИАЗ.

Revora never pushes to the clinic computer — the computer asks for work. This
service is the queue behind that question: it decides what is worth
transcribing, hands out one job at a time, takes the result back, and makes a
silent agent visible.
"""
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.ai.iaz.models import IazAgent, IazJob
from app.modules.ai.iaz.schemas import (
    IazAgentStatus, IazResultRequest, IazStatusResponse,
)
from app.modules.sales.models import Call

# A call this short cannot be scored (see CALL_SCORING.md), so it is not worth
# occupying the clinic computer with it.
MIN_CALL_SECONDS = 15

# A claimed job whose agent never came back. The clinic PC may have been shut
# down mid-call; the job has to return to the queue rather than hang forever.
CLAIM_TIMEOUT = timedelta(minutes=30)

# Beyond this the job is declared failed instead of being retried forever.
MAX_ATTEMPTS = 3

# How long an agent may stay quiet before the interface stops calling it healthy.
ONLINE_WINDOW = timedelta(minutes=5)
STALE_WINDOW = timedelta(hours=1)


class IazService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # ------------------------------------------------------------- queue

    def _eligible_calls(self, tenant_id: UUID) -> Select:
        """Calls that have a usable recording and no job yet."""
        already_queued = select(IazJob.call_id).where(IazJob.tenant_id == tenant_id)
        return (
            select(Call)
            .where(
                Call.tenant_id == tenant_id,
                Call.recording_url.is_not(None),
                Call.recording_url != "",
                func.coalesce(Call.duration_seconds, 0) >= MIN_CALL_SECONDS,
                Call.id.not_in(already_queued),
            )
            .order_by(Call.started_at.desc())
        )

    async def enqueue_pending(self, tenant_id: UUID, limit: int = 200) -> int:
        """Create jobs for calls that appeared since the last look.

        Done lazily here rather than inside the Kcell webhook: the webhook stays
        untouched, and a job is never lost just because the queue was written to
        while the agent was offline.
        """
        calls = (await self.session.scalars(self._eligible_calls(tenant_id).limit(limit))).all()
        for call in calls:
            self.session.add(
                IazJob(
                    tenant_id=tenant_id,
                    call_id=call.id,
                    status="queued",
                    recording_url=call.recording_url,
                )
            )
        if calls:
            await self.session.flush()
        return len(calls)

    async def requeue_stale(self, tenant_id: UUID) -> int:
        """Return abandoned jobs to the queue."""
        cutoff = datetime.now(UTC) - CLAIM_TIMEOUT
        stale = (
            await self.session.scalars(
                select(IazJob).where(
                    IazJob.tenant_id == tenant_id,
                    IazJob.status == "claimed",
                    IazJob.claimed_at < cutoff,
                )
            )
        ).all()
        for job in stale:
            if job.attempts >= MAX_ATTEMPTS:
                job.status = "failed"
                job.error_code = job.error_code or "AGENT_ABANDONED"
                job.error_message = job.error_message or "Agent did not return a result"
                job.completed_at = datetime.now(UTC)
            else:
                job.status = "queued"
                job.claimed_at = None
                job.claimed_by = None
        if stale:
            await self.session.flush()
        return len(stale)

    async def claim_next(self, tenant_id: UUID, hostname: str | None) -> IazJob | None:
        """Hand out exactly one job, safely even if two agents ask at once."""
        await self.requeue_stale(tenant_id)
        await self.enqueue_pending(tenant_id)

        job = await self.session.scalar(
            select(IazJob)
            .where(IazJob.tenant_id == tenant_id, IazJob.status == "queued")
            .order_by(IazJob.created_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if job is None:
            return None

        job.status = "claimed"
        job.claimed_at = datetime.now(UTC)
        job.claimed_by = (hostname or "")[:200] or None
        job.attempts += 1
        await self.session.flush()
        return job

    # ------------------------------------------------------------- results

    async def accept_result(self, tenant_id: UUID, payload: IazResultRequest) -> IazJob:
        """Store a transcript, or record why the agent could not produce one."""
        job = await self.session.scalar(
            select(IazJob).where(IazJob.tenant_id == tenant_id, IazJob.id == payload.job_id)
        )
        if job is None:
            raise LookupError("job not found")
        if job.status != "claimed":
            # A late duplicate from a retrying agent. Not an error, just ignored.
            return job

        now = datetime.now(UTC)
        job.engine = payload.engine
        job.engine_version = payload.engine_version
        job.processing_seconds = payload.processing_seconds
        job.audio_seconds = payload.audio_seconds

        if payload.error_code or not (payload.text or payload.segments):
            job.error_code = payload.error_code or "EMPTY_TRANSCRIPT"
            job.error_message = payload.error_message or "Agent returned no text"
            if job.attempts >= MAX_ATTEMPTS:
                job.status = "failed"
                job.completed_at = now
            else:
                job.status = "queued"
                job.claimed_at = None
                job.claimed_by = None
            await self.session.flush()
            return job

        job.transcript = {
            "text": payload.text or " ".join(s.text for s in payload.segments),
            "segments": [s.model_dump() for s in payload.segments],
        }
        job.transcript_received_at = now
        job.completed_at = now
        job.status = "done"
        job.error_code = None
        job.error_message = None

        if job.claimed_by:
            agent = await self.session.scalar(
                select(IazAgent).where(
                    IazAgent.tenant_id == tenant_id, IazAgent.hostname == job.claimed_by
                )
            )
            if agent is not None:
                agent.jobs_done += 1

        await self.session.flush()
        return job

    async def take_transcript(self, tenant_id: UUID, call_id: UUID) -> dict | None:
        """Give the transcript to the analysis step and stop storing it.

        Raw conversation text is deliberately not kept: once the analyst has
        read it, only its conclusions and short quotes remain.
        """
        job = await self.session.scalar(
            select(IazJob).where(
                IazJob.tenant_id == tenant_id,
                IazJob.call_id == call_id,
                IazJob.status == "done",
                IazJob.transcript.is_not(None),
            )
        )
        if job is None:
            return None
        transcript = job.transcript
        job.transcript = None
        job.transcript_cleared_at = datetime.now(UTC)
        await self.session.flush()
        return transcript

    # ------------------------------------------------------------- liveness

    async def heartbeat(
        self, tenant_id: UUID, hostname: str, version: str | None, last_error: str | None
    ) -> IazAgent:
        agent = await self.session.scalar(
            select(IazAgent).where(
                IazAgent.tenant_id == tenant_id, IazAgent.hostname == hostname
            )
        )
        now = datetime.now(UTC)
        if agent is None:
            agent = IazAgent(
                tenant_id=tenant_id, hostname=hostname, version=version,
                last_seen_at=now, jobs_done=0, last_error=last_error,
            )
            self.session.add(agent)
        else:
            agent.last_seen_at = now
            agent.version = version or agent.version
            agent.last_error = last_error
        await self.session.flush()
        return agent

    async def status(self, tenant_id: UUID) -> IazStatusResponse:
        now = datetime.now(UTC)
        agents = (
            await self.session.scalars(
                select(IazAgent)
                .where(IazAgent.tenant_id == tenant_id)
                .order_by(IazAgent.last_seen_at.desc())
            )
        ).all()

        reported: list[IazAgentStatus] = []
        for agent in agents:
            gap = now - agent.last_seen_at
            state = ("online" if gap <= ONLINE_WINDOW
                     else "stale" if gap <= STALE_WINDOW
                     else "offline")
            reported.append(
                IazAgentStatus(
                    hostname=agent.hostname,
                    version=agent.version,
                    last_seen_at=agent.last_seen_at,
                    seconds_since_seen=int(gap.total_seconds()),
                    state=state,
                    jobs_done=agent.jobs_done,
                    last_error=agent.last_error,
                )
            )

        overall = "never_connected"
        if reported:
            states = {a.state for a in reported}
            overall = ("online" if "online" in states
                       else "stale" if "stale" in states
                       else "offline")

        async def count(*conditions) -> int:
            return int(
                await self.session.scalar(
                    select(func.count()).select_from(IazJob).where(
                        IazJob.tenant_id == tenant_id, *conditions
                    )
                )
                or 0
            )

        # Each value is read on its own line and in a fixed order. Inlining these
        # into the response constructor hid the order the queries actually run in.
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        queued = await count(IazJob.status == "queued")
        claimed = await count(IazJob.status == "claimed")
        done_today = await count(IazJob.status == "done", IazJob.completed_at >= midnight)
        failed_today = await count(IazJob.status == "failed", IazJob.completed_at >= midnight)

        oldest = await self.session.scalar(
            select(func.min(IazJob.created_at)).where(
                IazJob.tenant_id == tenant_id, IazJob.status == "queued"
            )
        )
        oldest_queued_minutes = (
            int((now - oldest).total_seconds() // 60)
            if isinstance(oldest, datetime)
            else None
        )

        return IazStatusResponse(
            agents=reported,
            overall=overall,
            queued=queued,
            claimed=claimed,
            done_today=done_today,
            failed_today=failed_today,
            oldest_queued_minutes=oldest_queued_minutes,
        )
