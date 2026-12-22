"""HTTP contract examples for call recovery consumers."""

from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.database import get_db_session
from app.modules.ai.call_quality.router import router
from app.modules.ai.call_quality.intelligence import LossMapSignals
from app.modules.auth.dependencies import get_current_user
from app.modules.auth.models import UserRole


def test_analysis_endpoint_returns_complete_and_uncertain_contracts() -> None:
    tenant_id, call_id = uuid4(), uuid4()
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    user = SimpleNamespace(tenant_id=tenant_id, role=UserRole.OWNER)
    analysis = SimpleNamespace(
        id=uuid4(), call_id=call_id, tenant_id=tenant_id, status="ready",
        result="loss", score=65, score_reason="Observed handling",
        roles_resolved=True, engine_version="v2", summary="Price objection",
        criteria_scores=[], strengths=[], loss_reasons=[], recommendations=[],
        flags={}, evidence=[], languages=["ru"], mixed_language=False,
        confidence=0.9, needs_review=False, attempt_count=1, error_code=None,
        model_version="test", completed_at=None,
        loss_map_signals=LossMapSignals.model_validate({
            "eligible": True, "reason": "clear", "confidence": 0.9,
            "loss_reason_category": "price", "objection_category": "price",
            "promise": "call_back", "action_owner_role": "operator",
            "action_due_at": "2026-12-22T14:30", "next_action": "call_back",
            "evidence": [
                {"signal": signal, "timestamp_from": 1, "timestamp_to": 2}
                for signal in ("loss_reason", "objection", "promise", "action_due")
            ],
        }).model_dump(),
    )

    class Session:
        async def scalar(self, statement):
            return analysis

    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db_session] = lambda: Session()
    with TestClient(app) as client:
        response = client.get(f"/api/v1/call-quality/calls/{call_id}/analysis")
        assert response.status_code == 200
        complete = response.json()
        assert complete["source_call_path"] == f"/call-quality/calls/{call_id}/analysis"
        assert complete["loss_map_signals"]["promise"] == "call_back"
        assert complete["loss_map_signals"]["action_due_at"] == "2026-12-22T14:30"

        analysis.status = "needs_review"
        analysis.result = "unclear"
        analysis.score = None
        analysis.score_reason = "Speaker roles unresolved"
        analysis.roles_resolved = False
        analysis.needs_review = True
        analysis.loss_map_signals = LossMapSignals().model_dump()
        uncertain = client.get(f"/api/v1/call-quality/calls/{call_id}/analysis")
        assert uncertain.status_code == 200
        body = uncertain.json()
        assert body["score"] is None
        assert body["loss_map_signals"]["loss_reason_category"] == "unknown"
        assert body["loss_map_signals"]["action_due_at"] is None
        assert body["loss_map_signals"]["eligible"] is False
