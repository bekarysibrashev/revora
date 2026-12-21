from types import SimpleNamespace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from app.modules.integrations.canonical_writer import CanonicalWriteError
from app.modules.integrations.schemas import OneCOperationalBatchRequest
from app.modules.integrations.repository import IntegrationRepository
from app.modules.integrations.service import IntegrationService


class _Writer:
    def __init__(self) -> None:
        self.rows: list[tuple[object, str, dict[str, object]]] = []

    async def write(self, *, tenant_id, target_entity, data):
        if data.get("external_id") == "bad":
            raise CanonicalWriteError("invalid test row")
        self.rows.append((tenant_id, target_entity, data))
        return uuid4()


class _Repository:
    def __init__(self) -> None:
        self.connection = SimpleNamespace(settings={}, status="connected")
        self.marked = None

    async def match_one_c_branch_code(self, tenant_id, label):
        return "seifullina" if label == "SAN (Сейфуллина)" else None

    async def single_active_branch_code(self, tenant_id):
        return None

    async def get_connection(self, tenant_id, connection_id):
        return self.connection

    async def mark_connection_synced(self, connection, *, entity, synced_at, received, upserted, rejected):
        self.marked = (entity, received, upserted, rejected)


@pytest.mark.asyncio
async def test_operational_batch_maps_branch_and_quarantines_expected_bad_row() -> None:
    tenant_id, connection_id = uuid4(), uuid4()
    repository, writer = _Repository(), _Writer()
    service = IntegrationService(repository, writer)
    payload = OneCOperationalBatchRequest.model_validate({
        "batch_id": "patients-1",
        "cursor": "200",
        "records": [
            {
                "target_entity": "patient",
                "data": {
                    "external_id": "patient-1",
                    "branch_key": "unit-guid",
                    "branch_label": "SAN (Сейфуллина)",
                    "phone_hash": "a" * 64,
                },
            },
            {"target_entity": "patient", "data": {"external_id": "bad"}},
        ],
    })

    result = await service.ingest_one_c_operational_batch(
        tenant_id=tenant_id,
        connection_id=connection_id,
        branch_code_map={},
        payload=payload,
    )

    assert result.received == 2
    assert result.upserted == 1
    assert result.rejected == 1
    assert result.cursor == "200"
    assert writer.rows[0][2]["branch_code"] == "seifullina"
    assert "branch_key" not in writer.rows[0][2]
    assert repository.marked == ("operational_batch", 2, 1, 1)


def test_operational_batch_route_requires_connector_token() -> None:
    app = create_app(Settings(_env_file=None, app_env="test"))
    payload = {
        "batch_id": "patients-1",
        "records": [{
            "target_entity": "patient",
            "data": {"external_id": "patient-1"},
        }],
    }
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/integrations/1c/operational-records/batch",
            json=payload,
        )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "CONNECTOR_TOKEN_REQUIRED"


def test_operational_batch_rejects_arbitrary_target() -> None:
    with pytest.raises(ValueError):
        OneCOperationalBatchRequest.model_validate({
            "batch_id": "unsafe",
            "records": [{
                "target_entity": "users",
                "data": {"external_id": "x"},
            }],
        })


def test_operational_batch_allows_normalized_one_c_expense_fact() -> None:
    payload = OneCOperationalBatchRequest.model_validate({
        "batch_id": "expenses-1",
        "records": [{
            "target_entity": "expense_fact",
            "data": {
                "external_id": "expense-guid",
                "occurred_on": "2026-06-01",
                "amount": "125000.50",
                "paid_amount": "125000.50",
                "currency": "KZT",
                "category_name": "Аренда",
            },
        }],
    })

    assert payload.records[0].target_entity == "expense_fact"


@pytest.mark.asyncio
async def test_report_receipt_keeps_operational_rejection_visible() -> None:
    class Session:
        async def flush(self):
            pass

    repository = IntegrationRepository(Session())
    connection = SimpleNamespace(settings={}, status="awaiting_data")
    first = datetime(2026, 12, 21, 10, tzinfo=UTC)
    await repository.mark_connection_synced(
        connection, entity="operational_batch", synced_at=first,
        received=2, upserted=1, rejected=1,
    )
    assert connection.status == "needs_attention"
    assert connection.settings["last_synced_at"] is None

    await repository.mark_connection_synced(
        connection, entity="report_snapshot", synced_at=first + timedelta(minutes=1),
        received=1, upserted=1,
    )
    assert connection.status == "needs_attention"
    assert connection.settings["last_operational_rejected"] == 1
    assert connection.settings["last_report_at"] is not None

    await repository.mark_connection_synced(
        connection, entity="operational_batch", synced_at=first + timedelta(minutes=2),
        received=2, upserted=2,
    )
    assert connection.status == "connected"
    assert connection.settings["last_operational_rejected"] == 0
