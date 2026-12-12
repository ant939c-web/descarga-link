import os
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "tests"))

_tmp = Path(tempfile.mkdtemp(prefix="vdp-test-"))
os.environ.update({
    "VDP_ENVIRONMENT": "test",
    "VDP_ENABLE_TEST_ADAPTER": "true",
    "VDP_SECRET_KEY": "test-secret",
    "VDP_ADMIN_PASSWORD": "admin-test-pass",
    "VDP_DATA_DIR": str(_tmp),
    "VDP_DATABASE_URL": f"sqlite:///{_tmp / 'test.db'}",
    "VDP_DOWNLOADS_DIR": str(_tmp / "downloads"),
    "VDP_LOG_FILE": str(_tmp / "logs" / "app.log"),
})


@pytest.fixture(scope="session")
def media_server():
    from media_fixture import build_media, serve
    root = build_media(Path(tempfile.gettempdir()) / "vdp-media-fixture")
    httpd, port = serve(root)
    yield f"http://127.0.0.1:{port}"
    httpd.shutdown()


@pytest.fixture(scope="session")
def client():
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="session", autouse=True)
def _no_ad_gate_by_default(client):
    """Las pruebas de descargas existentes no pasan por anuncios; test_monetization los activa."""
    from app.services.settings_service import runtime_settings
    runtime_settings.update("monetization", {"ad_gate_enabled": False})
    yield


@pytest.fixture(autouse=True)
def _reset_limits():
    from app.core.security import limiter
    limiter.reset()
    yield


def wait_job(client, job_id, timeout=60, until=("completed", "failed", "canceled")):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/downloads/{job_id}").json()["job"]
        if job["status"] in until:
            return job
        time.sleep(0.25)
    raise AssertionError(f"timeout esperando el trabajo {job_id}: {job}")
