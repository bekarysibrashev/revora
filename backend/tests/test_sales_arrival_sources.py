from datetime import date
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.modules.sales.repository import SalesRepository


@pytest.mark.asyncio
async def test_arrival_sources_deduplicate_visits_and_scope_access():
    session = Mock()
    session.execute = AsyncMock(return_value=Mock(all=lambda: [("kcell", 2), ("unknown", 1)]))
    tenant, branch, employee = uuid4(), uuid4(), uuid4()
    rows = await SalesRepository(session).arrivals_by_source(
        tenant, date(2026, 12, 1), date(2026, 12, 31), [branch], employee
    )
    assert rows == [{"source": "kcell", "patients": 2}, {"source": "unknown", "patients": 1}]
    statement = session.execute.call_args.args[0]
    sql = str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "GROUP BY appointments.patient_id" in sql
    assert "appointments.has_reception IS true" in sql
    assert "leads.created_at <= anon_1.first_at" in sql
    assert str(tenant) in sql and str(branch) in sql and str(employee) in sql
    assert "patients.lead_source" in sql


@pytest.mark.asyncio
async def test_arrival_sources_empty_scope_does_not_leak_other_branches():
    session = Mock()
    session.execute = AsyncMock(return_value=Mock(all=lambda: []))
    assert await SalesRepository(session).arrivals_by_source(
        uuid4(), date(2026, 12, 1), date(2026, 12, 31), [], None
    ) == []
    sql = str(session.execute.call_args.args[0].compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
    ))
    assert "1 != 1" in sql
