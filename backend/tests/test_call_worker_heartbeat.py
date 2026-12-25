from types import SimpleNamespace

import pytest

from app.modules.ai.call_quality import embedded_worker


@pytest.mark.asyncio
async def test_embedded_worker_heartbeat_is_durable(monkeypatch):
    class Session:
        def __init__(self):
            self.row = None
            self.commits = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def scalar(self, _statement):
            return self.row

        def add(self, row):
            self.row = row

        async def commit(self):
            self.commits += 1

    session = Session()

    def factory():
        return session

    monkeypatch.setattr(embedded_worker, "AsyncSessionFactory", factory)
    worker = embedded_worker.EmbeddedCallWorker(SimpleNamespace())

    await worker._record_heartbeat("running")
    first_timestamp = session.row.last_heartbeat_at
    await worker._record_heartbeat("stopped")

    assert session.row.worker_name == "embedded_call_worker"
    assert session.row.state == "stopped"
    assert session.row.last_heartbeat_at >= first_timestamp
    assert session.commits == 2
