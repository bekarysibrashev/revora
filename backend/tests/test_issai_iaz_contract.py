from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.modules.ai.call_quality.issai_adapter import IssaiSegment, IssaiResult
from app.modules.ai.iaz.models import IazAgent, IazJob
from app.modules.ai.iaz.schemas import IazResultRequest
from app.modules.ai.iaz.service import IazService


class FakeSession:
    def __init__(self, scalar_results):
        self.scalar_results = list(scalar_results)

    async def scalar(self, *_args, **_kwargs):
        return self.scalar_results.pop(0) if self.scalar_results else None

    async def flush(self):
        return None


@pytest.mark.asyncio
async def test_issai_result_round_trips_through_local_worker_contract() -> None:
    tenant_id = uuid4()
    job = IazJob(
        tenant_id=tenant_id, call_id=uuid4(), status="claimed",
        recording_url="https://kcell.example/recording.mp3", attempts=1,
        claimed_by="CLINIC-PC",
    )
    job.id = uuid4()
    agent = IazAgent(
        tenant_id=tenant_id, hostname="CLINIC-PC",
        last_seen_at=datetime.now(UTC), jobs_done=0,
    )
    result = IssaiResult(
        text="[0.0–1.5] SPEAKER_00: Сәлеметсіз бе",
        segments=(IssaiSegment(0, 1500, "Сәлеметсіз бе", "SPEAKER_00"),),
        diarization_available=True,
    )
    payload = IazResultRequest(
        job_id=job.id, text=result.text,
        segments=[segment.__dict__ for segment in result.segments],
        engine=result.engine, engine_version=result.engine_version,
    )

    stored = await IazService(FakeSession([job, agent])).accept_result(tenant_id, payload)

    assert stored.status == "done"
    assert stored.transcript["text"] == result.text
    assert stored.transcript["segments"][0]["speaker"] == "SPEAKER_00"
    assert stored.engine == "issai"
    assert agent.jobs_done == 1
