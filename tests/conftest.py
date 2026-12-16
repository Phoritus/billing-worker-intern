import socket
import threading
import time

import pytest
import uvicorn

from mock_provider.server import MockSettings, create_app
from worker.config import Settings
from worker.queue import JobQueue

TEST_API_KEY = "sk_test_unit"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def queue(tmp_path):
    q = JobQueue(str(tmp_path / "jobs.db"))
    yield q
    q.close()


@pytest.fixture
def provider():
    """A fault-free mock provider on a random local port. Yields (base_url, state)."""
    app = create_app(MockSettings.reliable())
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("mock provider did not start")
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}", app.state.mock
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture
def settings(tmp_path, provider):
    url, _ = provider
    return Settings(
        queue_db_path=str(tmp_path / "jobs.db"),
        provider_url=url,
        provider_api_key=TEST_API_KEY,
        worker_poll_interval=0.01,
        chaos_kill_rate=0.0,
    )
