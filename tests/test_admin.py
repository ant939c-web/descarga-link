"""Panel administrativo: autenticación, estadísticas, límites, adaptadores y bloqueos."""
import pytest
from fastapi.testclient import TestClient

H = {"X-Requested-With": "vdp"}


@pytest.fixture(scope="module")
def admin(client):
    from app.main import app
    c = TestClient(app)
    assert c.get("/api/admin/stats").status_code == 401
    assert c.post("/api/admin/login", json={"password": "mal"}).status_code == 401
    assert c.post("/api/admin/login", json={"password": "admin-test-pass"}).status_code == 200
    return c


def test_stats(admin, client, media_server):
    client.post("/api/analyze", json={"url": f"{media_server}/master.m3u8"})
    s = admin.get("/api/admin/stats").json()
    assert {"users_total", "jobs_by_status", "platforms", "storage", "queue", "daily"} <= set(s)


def test_csrf_header_required(admin):
    assert admin.put("/api/admin/settings/limits", json={"max_concurrent_jobs": 2}).status_code == 403
    assert admin.put("/api/admin/settings/limits", json={"max_concurrent_jobs": 2}, headers=H).status_code == 200


def test_settings_validation(admin):
    assert admin.put("/api/admin/settings/limits", json={"unknown": 1}, headers=H).status_code == 422
    assert admin.put("/api/admin/settings/limits", json={"max_filesize_mb": "x"}, headers=H).status_code == 422
    r = admin.put("/api/admin/settings/plans", json={"free": {"daily_downloads": 50}}, headers=H)
    assert r.json()["free"]["daily_downloads"] == 50


def test_disable_adapter(admin, client, media_server):
    assert admin.patch("/api/admin/adapters/testsource", json={"enabled": False}, headers=H).status_code == 200
    from app.services.settings_service import runtime_settings
    runtime_settings.invalidate()
    r = client.post("/api/analyze", json={"url": f"{media_server}/master.m3u8"})
    assert r.json()["error"]["code"] == "platform_disabled"
    admin.patch("/api/admin/adapters/testsource", json={"enabled": True}, headers=H)
    runtime_settings.invalidate()


def test_verify_adapter_marks_verified(admin, media_server):
    r = admin.post("/api/admin/adapters/testsource/verify", json={"url": f"{media_server}/master.m3u8"}, headers=H)
    assert r.json()["verified"] is True, r.json()
    item = next(a for a in admin.get("/api/admin/adapters").json()["items"] if a["key"] == "testsource")
    assert item["verified"]


def test_verify_failure_keeps_unverified(admin, media_server):
    r = admin.post("/api/admin/adapters/testsource/verify", json={"url": f"{media_server}/private/x.m3u8"},
                   headers=H)
    assert r.json()["verified"] is False


def test_users_plan_and_block(admin, client):
    client.get("/api/me")
    users = admin.get("/api/admin/users").json()["items"]
    uid = users[0]["id"]
    assert admin.patch(f"/api/admin/users/{uid}", json={"plan": "premium"}, headers=H).status_code == 200
    assert admin.patch(f"/api/admin/users/{uid}", json={"plan": "gold"}, headers=H).status_code == 422


def test_ip_block(admin):
    from app.main import app
    victim = TestClient(app)
    assert admin.post("/api/admin/blocks", json={"ip": "testclient", "reason": "abuso", "minutes": 5},
                      headers=H).status_code == 200
    assert victim.get("/api/platforms").status_code == 403
    assert admin.delete("/api/admin/blocks/testclient", headers=H).status_code in (200, 403)
    from app.core.security import unblock_ip
    unblock_ip("testclient")
    assert victim.get("/api/platforms").status_code == 200


def test_errors_and_downloads_listing(admin):
    assert "items" in admin.get("/api/admin/errors").json()
    assert "items" in admin.get("/api/admin/downloads").json()


def test_ads_slot_isolated(admin, client):
    admin.put("/api/admin/settings/ads", json={"enabled": True, "slots": {"footer": {"enabled": True,
              "html": "<p>Anuncio</p>"}}}, headers=H)
    from app.services.settings_service import runtime_settings
    runtime_settings.invalidate()
    r = client.get("/api/ad/footer")
    assert r.status_code == 200 and "Anuncio" in r.text
    assert r.headers["x-frame-options"] == "SAMEORIGIN"
    admin.put("/api/admin/settings/ads", json={"enabled": False}, headers=H)
    runtime_settings.invalidate()


def test_cleanup_expires_old_files(admin, client, media_server):
    import datetime as dt
    from pathlib import Path
    from conftest import wait_job
    from app.core.db import utcnow
    from app.services.jobs import cleanup_expired
    res = client.post("/api/analyze", json={"url": f"{media_server}/master.m3u8?c=1"}).json()
    job = client.post("/api/downloads", json={"token": res["token"], "option_id": "mp3"}).json()["job"]
    job = wait_job(client, job["id"])
    assert job["status"] == "completed"
    out = cleanup_expired(now=utcnow() + dt.timedelta(days=1))
    assert out["expired_files"] >= 1
    assert client.get(f"/api/downloads/{job['id']}").json()["job"]["status"] == "expired"
    assert client.get(f"/api/downloads/{job['id']}/file").status_code == 409
