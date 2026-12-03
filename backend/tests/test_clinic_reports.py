"""Checks for the report sync boundary without a live clinic or paid API."""
import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.core.errors import AppError
from app.modules.ai.iaz.router import ClinicReportInput, receive_report, clinic_report_audio, list_clinic_reports
from app.modules.auth.models import UserRole


def test_report_upsert_uses_agent_clinic():
    tenant_id = uuid4()
    agent = SimpleNamespace(tenant_id=tenant_id)
    session = SimpleNamespace(execute=AsyncMock())
    report = ClinicReportInput(local_id='call1', source_updated_at=datetime.now(timezone.utc),
                               payload={'id': 'call1', 'status': 'complete'})
    result = asyncio.run(receive_report(report, agent, session))
    statement = session.execute.await_args.args[0]
    compiled = statement.compile(dialect=postgresql.dialect())
    assert result.status == 'ok'
    assert tenant_id in compiled.params.values()
    assert 'ON CONFLICT' in str(compiled)


def test_report_rejects_mismatched_id():
    report = ClinicReportInput(local_id='call1', source_updated_at=datetime.now(timezone.utc),
                               payload={'id': 'other'})
    session = SimpleNamespace(execute=AsyncMock())
    with pytest.raises(AppError):
        asyncio.run(receive_report(report, SimpleNamespace(tenant_id=uuid4()), session))
    session.execute.assert_not_awaited()


def test_audio_uses_matched_call_from_same_clinic(monkeypatch):
    from app.core import config
    from app.modules.ai.call_quality import audio
    clinic = uuid4()
    user = SimpleNamespace(tenant_id=clinic, role=UserRole.OWNER)
    report = SimpleNamespace(payload={'status': 'complete', 'kcell_external_id': 'kcell1'})
    call = SimpleNamespace(recording_url='https://example.com/record.mp3')
    session = SimpleNamespace(get=AsyncMock(return_value=report), scalar=AsyncMock(return_value=call))

    class Loader:
        def __init__(self, settings):
            pass

        async def load(self, url):
            assert url == call.recording_url
            return b'example audio', 'record.mp3', 'audio/mpeg'

    monkeypatch.setattr(config, 'get_settings', lambda: None)
    monkeypatch.setattr(audio, 'RecordingLoader', Loader)
    response = asyncio.run(clinic_report_audio('local1', user, session))
    assert response.body == b'example audio'
    query = session.scalar.await_args.args[0].compile(dialect=postgresql.dialect())
    assert clinic in query.params.values()
    assert 'kcell1' in query.params.values()


def test_manual_audio_never_fetches_unrelated_call():
    user = SimpleNamespace(tenant_id=uuid4(), role=UserRole.OWNER)
    session = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(payload={'status': 'complete'})),
                              scalar=AsyncMock())
    with pytest.raises(AppError):
        asyncio.run(clinic_report_audio('manual', user, session))
    session.scalar.assert_not_awaited()


def test_report_list_does_not_return_full_transcript():
    user = SimpleNamespace(tenant_id=uuid4(), role=UserRole.OWNER)
    payload = {'id': 'local1', 'title': 'Call', 'transcript': 'private transcript',
               'result': {'comparison': {'variants': {'A': {'intent': 'Consultation', 'summary': 'private summary'}}}}}
    session = SimpleNamespace(scalars=AsyncMock(return_value=SimpleNamespace(all=lambda: [SimpleNamespace(payload=payload)])))
    result = asyncio.run(list_clinic_reports(user, session, 0, 100))
    assert 'transcript' not in result['items'][0]
    assert 'summary' not in result['items'][0]['result']['comparison']['variants']['A']
    assert result['items'][0]['result']['comparison']['variants']['A']['intent'] == 'Consultation'
