"""App de escritorio: seguridad del servidor local, guardar en Descargas y licencia Premium por código.

La app usa exactamente la misma plataforma (análisis, cola, FFmpeg) pero en 127.0.0.1 del usuario.
"""
import pytest
from fastapi.testclient import TestClient

from conftest import wait_job

TOKEN = "t" * 43
PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"


@pytest.fixture()
def desktop(client, tmp_path, monkeypatch):
    from app.core.config import get_settings
    from app.desktop import license as lic
    s = get_settings()
    for k, v in {"desktop": True, "desktop_token": TOKEN, "desktop_port": PORT,
                 "desktop_save_dir": tmp_path / "Descargas", "license_server": "https://web.test"}.items():
        monkeypatch.setattr(s, k, v)
    lic.reset_cache_for_tests()
    (s.data_dir / "license.json").unlink(missing_ok=True)
    from app.main import create_app
    app = create_app()  # sin lifespan: la cola ya está iniciada por el cliente de la sesión
    app.state.portal = client.portal  # mismo bucle de eventos que la cola de descargas (como en la app real)
    yield app, s
    lic.reset_cache_for_tests()
    (s.data_dir / "license.json").unlink(missing_ok=True)


def logged(app):
    c = TestClient(app, base_url=BASE, follow_redirects=False)
    c.portal = app.state.portal
    r = c.get(f"/desktop/start?t={TOKEN}")
    assert r.status_code == 303 and "vdp_desk" in r.headers["set-cookie"].lower()
    assert "samesite=strict" in r.headers["set-cookie"].lower()
    return c


def test_local_server_rejects_other_websites(desktop):
    app, _ = desktop
    anon = TestClient(app, base_url=BASE)
    # sin el token de la app: ni la API ni la página
    assert anon.get("/api/me").status_code == 403
    assert anon.get("/").status_code == 403
    assert anon.get("/desktop/start?t=malo").status_code == 403
    c = logged(app)
    assert c.get("/api/me").status_code == 200
    # DNS rebinding: otro nombre de host apuntando a 127.0.0.1
    assert c.get("/api/me", headers={"host": f"evil.com:{PORT}"}).status_code == 403
    # una web externa intentando llamar al servidor local
    assert c.post("/api/analyze", json={"url": "x"}, headers={"origin": "https://evil.com"}).status_code == 403
    # el panel de administración no existe en la app
    assert c.get("/admin").status_code == 404 and c.get("/api/admin/stats").status_code == 404
    me = c.get("/api/me").json()
    assert me["desktop"] is True and me["billing"]["enabled"] is False


def test_download_and_save_to_folder(desktop, media_server):
    app, s = desktop
    c = logged(app)
    a = c.post("/api/analyze", json={"url": f"{media_server}/master.m3u8"})
    assert a.status_code == 200, a.text
    r = c.post("/api/downloads", json={"token": a.json()["token"], "option_id": "mp3"})
    assert r.status_code == 201, r.text
    job = wait_job(c, r.json()["job"]["id"])
    assert job["status"] == "completed"
    saved = c.post(f"/api/desktop/save/{job['id']}").json()
    path = s.desktop_save_dir / saved["name"]
    assert path.exists() and path.suffix == ".mp3" and path.stat().st_size == job["file_size"]
    # guardar dos veces no duplica el archivo
    again = c.post(f"/api/desktop/save/{job['id']}").json()
    assert again["already"] and again["path"] == saved["path"]
    # nadie puede guardar trabajos inexistentes ni rutas manipuladas
    assert c.post("/api/desktop/save/../../etc").status_code in (404, 405)
    assert c.post("/api/desktop/save/" + "0" * 32).status_code == 404


def test_safe_file_names():
    from app.api.desktop import safe_name
    assert safe_name('a<b>:c"/d\\e|f?g*.mp4') == "a_b__c__d_e_f_g_.mp4"
    assert safe_name("CON.mp4") == "_CON.mp4"
    assert safe_name("  . ") == "video"
    assert len(safe_name("x" * 400 + ".mp4")) <= 154


def test_external_links_only_fixed_targets(desktop, monkeypatch):
    app, _ = desktop
    opened = []
    import webbrowser
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url))
    c = logged(app)
    assert c.post("/api/desktop/open/premium").status_code == 200
    assert opened == ["https://web.test/#/premium"]
    assert c.post("/api/desktop/open/javascript:alert(1)").status_code == 404


def test_license_flow_with_web(desktop, monkeypatch):
    """La app valida el código contra la web real (las llamadas se hacen al mismo servidor de pruebas)."""
    app, s = desktop
    from app.desktop import license as lic
    from app.core.db import Subscription, session_scope
    from app.services.billing import new_access_code
    import datetime as dt

    web_app_settings = {"desktop": False}
    web = TestClient(__import__("app.main", fromlist=["app"]).app)  # la web (modo normal)

    def call_web(path, body, timeout=15):
        monkeypatch.setattr(s, "desktop", web_app_settings["desktop"])
        try:
            r = web.post(path, json=body)
        finally:
            monkeypatch.setattr(s, "desktop", True)
        if r.status_code >= 400:
            err = r.json()["error"]
            raise lic.LicenseError(err["code"], err["message"], r.status_code)
        return r.json()
    monkeypatch.setattr(lic, "_post", call_web)

    with session_scope() as db:
        code = new_access_code()
        db.add(Subscription(owner_user_id="o" * 32, provider="paypal", provider_subscription_id="I-DESK1",
                            status="active", access_code=code,
                            current_period_end=__import__("app.core.db", fromlist=["utcnow"]).utcnow() + dt.timedelta(days=20)))
    c = logged(app)
    assert c.get("/api/me").json()["plan"]["name"] == "free"
    bad = c.post("/api/desktop/license/activate", json={"code": "VDP-AAAA-BBBB-CCCC"})
    assert bad.status_code == 404 and bad.json()["error"]["code"] == "invalid_code"
    ok = c.post("/api/desktop/license/activate", json={"code": code.lower().replace("-", " ")})
    assert ok.status_code == 200, ok.text
    assert ok.json()["active"] and ok.json()["code_hint"].endswith(code[-4:])
    me = c.get("/api/me").json()
    assert me["plan"]["name"] == "premium" and me["ads_per_download"] == 0
    # la suscripción se cancela/vence en la web -> la app lo detecta al revalidar
    with session_scope() as db:
        sub = db.query(Subscription).filter_by(access_code=code).one()
        sub.status = "past_due"
    assert c.post("/api/desktop/license/refresh").json()["active"] is False
    assert c.get("/api/me").json()["plan"]["name"] == "free"
    # sin internet se conserva el último estado válido (periodo de gracia)
    with session_scope() as db:
        db.query(Subscription).filter_by(access_code=code).one().status = "active"
    c.post("/api/desktop/license/refresh")

    def offline(*a, **k):
        raise lic.LicenseError("offline", "sin internet", 503)
    monkeypatch.setattr(lic, "_post", offline)
    assert c.post("/api/desktop/license/refresh").json()["active"] is True
    # ...pero no para siempre
    data = lic._load()
    data["checked_at"] = (__import__("app.core.db", fromlist=["utcnow"]).utcnow() - dt.timedelta(days=8)).isoformat()
    assert lic.is_active() is False
    # desactivar libera el dispositivo aunque no haya internet
    assert c.post("/api/desktop/license/deactivate").json()["active"] is False


def test_web_license_device_limit(client):
    """En la web: cada instalación cuenta como dispositivo (máximo 3 por suscripción)."""
    import datetime as dt
    from app.core.db import Subscription, session_scope
    from app.services.billing import new_access_code
    with session_scope() as db:
        code = new_access_code()
        db.add(Subscription(owner_user_id="p" * 32, provider="paddle", provider_subscription_id="sub_desk",
                            status="active", access_code=code,
                            current_period_end=__import__("app.core.db", fromlist=["utcnow"]).utcnow() + dt.timedelta(days=20)))
    devices = [f"device{i}-" + "x" * 30 for i in range(4)]
    for d in devices[:3]:
        r = client.post("/api/license/activate", json={"device_id": d, "code": code})
        assert r.status_code == 200 and r.json()["active"]
    r = client.post("/api/license/activate", json={"device_id": devices[3], "code": code})
    assert r.status_code == 409 and r.json()["error"]["code"] == "too_many_devices"
    assert client.post("/api/license/deactivate", json={"device_id": devices[0]}).json() == {"active": False}
    assert client.post("/api/license/activate", json={"device_id": devices[3], "code": code}).json()["active"]
    assert client.post("/api/license/status", json={"device_id": devices[0]}).json()["active"] is False
    assert client.post("/api/license/status", json={"device_id": devices[3]}).json()["active"] is True
    # identificadores inválidos
    assert client.post("/api/license/status", json={"device_id": "corto"}).status_code == 422
    assert client.get("/api/desktop/latest").status_code == 200


def test_download_page_uses_configured_installer(client, monkeypatch):
    from app.core.config import get_settings
    s = get_settings()
    assert client.get("/descargar-app").status_code == 200
    assert client.get("/api/desktop/latest").json() == {"version": None, "url": None}
    monkeypatch.setattr(s, "desktop_latest_version", "1.2.0")
    monkeypatch.setattr(s, "desktop_download_url", "https://github.com/x/y/releases/download/v1.2.0/setup.exe")
    assert client.get("/api/desktop/latest").json()["version"] == "1.2.0"
