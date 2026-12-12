"""Plan Premium (Stripe) y anuncios obligatorios por descarga para el plan gratuito.

Las llamadas a la API de Stripe se simulan (no hay red en el entorno de pruebas), pero los webhooks se
firman y verifican con la librería oficial de Stripe exactamente como en producción.
"""
import hashlib
import hmac
import json
import time
from types import SimpleNamespace

import pytest
import stripe
from fastapi.testclient import TestClient

from conftest import wait_job

WEBHOOK_SECRET = "whsec_test_secret"


@pytest.fixture(scope="module", autouse=True)
def monetization_on(client):
    from app.core.config import get_settings
    from app.services.settings_service import runtime_settings
    s = get_settings()
    s.stripe_secret_key, s.stripe_webhook_secret = "sk_test_dummy", WEBHOOK_SECRET
    runtime_settings.update("monetization", {"ad_gate_enabled": True, "ads_per_download": 2, "ad_seconds": 1})
    yield
    runtime_settings.update("monetization", {"ad_gate_enabled": False, "ad_seconds": 15})
    s.stripe_secret_key = s.stripe_webhook_secret = ""


def new_client():
    from app.main import app
    return TestClient(app)


def analyze(c, media_server, q="m"):
    r = c.post("/api/analyze", json={"url": f"{media_server}/master.m3u8?{q}=1"})
    assert r.status_code == 200, r.text
    return r.json()


def watch_ads(c, token, option_id):
    gate = c.post("/api/ads/gate", json={"token": token, "option_id": option_id}).json()
    for i in range(gate["required"]):
        c.post(f"/api/ads/gate/{gate['gate_id']}/start/{i}")
        time.sleep(1.05)
        r = c.post(f"/api/ads/gate/{gate['gate_id']}/complete/{i}")
        assert r.status_code == 200, r.text
    return gate["gate_id"]


# ------------------------------------------------------------------ anuncios
def test_free_user_needs_two_ads(media_server):
    c = new_client()
    me = c.get("/api/me").json()
    assert me["ads_per_download"] == 2 and me["plan"]["name"] == "free"
    a = analyze(c, media_server, "ads1")
    r = c.post("/api/downloads", json={"token": a["token"], "option_id": "v360"})
    assert r.status_code == 402 and r.json()["error"]["code"] == "ads_required"


def test_ads_cannot_be_skipped(media_server):
    c = new_client()
    a = analyze(c, media_server, "ads2")
    gate = c.post("/api/ads/gate", json={"token": a["token"], "option_id": "v360"}).json()
    assert gate["required"] == 2 and len(gate["ads"]) == 2
    gid = gate["gate_id"]
    # no se puede empezar el segundo antes del primero
    assert c.post(f"/api/ads/gate/{gid}/start/1").status_code == 409
    c.post(f"/api/ads/gate/{gid}/start/0")
    # completar antes del tiempo mínimo (medido en el servidor) se rechaza
    assert c.post(f"/api/ads/gate/{gid}/complete/0").status_code == 425
    time.sleep(1.05)
    assert c.post(f"/api/ads/gate/{gid}/complete/0").status_code == 200
    # con un solo anuncio visto no puede descargar
    r = c.post("/api/downloads", json={"token": a["token"], "option_id": "v360", "gate_id": gid})
    assert r.status_code == 402


def test_download_after_two_ads_and_gate_single_use(media_server):
    c = new_client()
    a = analyze(c, media_server, "ads3")
    gid = watch_ads(c, a["token"], "v360")
    # la puerta no sirve para otra opción
    assert c.post("/api/downloads", json={"token": a["token"], "option_id": "mp3", "gate_id": gid}).status_code == 409
    r = c.post("/api/downloads", json={"token": a["token"], "option_id": "v360", "gate_id": gid})
    assert r.status_code == 201, r.text
    assert wait_job(c, r.json()["job"]["id"])["status"] == "completed"
    # de un solo uso
    r2 = c.post("/api/downloads", json={"token": a["token"], "option_id": "mp3", "gate_id": gid})
    assert r2.status_code == 404


def test_other_user_cannot_use_my_gate(media_server):
    c1, c2 = new_client(), new_client()
    a = analyze(c1, media_server, "ads4")
    gid = watch_ads(c1, a["token"], "n360")
    analyze(c2, media_server, "ads4")
    assert c2.post("/api/downloads", json={"token": a["token"], "option_id": "n360", "gate_id": gid}).status_code == 404


def test_download_ad_slot_falls_back_to_house_ad(client):
    r = client.get("/api/ad/download_1")
    assert r.status_code == 200 and "Premium" in r.text and "$5" in r.text
    assert "default-src 'none'" in r.headers["content-security-policy"]


# ------------------------------------------------------------------ Stripe
def signed(payload: dict):
    body = json.dumps(payload)
    t = int(time.time())
    sig = hmac.new(WEBHOOK_SECRET.encode(), f"{t}.{body}".encode(), hashlib.sha256).hexdigest()
    return body, {"stripe-signature": f"t={t},v1={sig}", "content-type": "application/json"}


def sub_object(sid, user_id, status="active", end=None):
    return {"id": sid, "object": "subscription", "customer": "cus_123", "status": status,
            "cancel_at_period_end": False, "metadata": {"user_id": user_id},
            "items": {"data": [{"current_period_end": end or int(time.time()) + 30 * 86400}]}}


def event(etype, obj):
    return {"id": f"evt_{etype}", "object": "event", "type": etype, "data": {"object": obj}}


def user_id_of(c):
    from app.core.security import unsign
    c.get("/api/me")
    return unsign(c.cookies.get("vdp_uid"))


def test_checkout_creates_5_usd_monthly_session(monkeypatch):
    captured = {}

    def fake_create(**kw):
        captured.update(kw)
        return SimpleNamespace(url="https://checkout.stripe.com/c/pay/cs_test_x", id="cs_test_x")
    monkeypatch.setattr(stripe.checkout.Session, "create", staticmethod(fake_create))
    c = new_client()
    uid = user_id_of(c)
    cfg = c.get("/api/billing/status").json()["billing"]
    assert cfg["enabled"] and "stripe" in cfg["providers"]
    assert (cfg["price_cents"], cfg["currency"], cfg["interval"]) == (500, "usd", "month")
    r = c.post("/api/billing/checkout", json={"provider": "stripe"})
    assert r.json()["url"].startswith("https://checkout.stripe.com/")
    item = captured["line_items"][0]["price_data"]
    assert item["unit_amount"] == 500 and item["currency"] == "usd" and item["recurring"] == {"interval": "month"}
    assert captured["mode"] == "subscription" and captured["client_reference_id"] == uid


def test_webhook_rejects_bad_signature(client):
    body, headers = signed(event("customer.subscription.updated", sub_object("sub_x", "u")))
    headers["stripe-signature"] = headers["stripe-signature"][:-4] + "abcd"
    assert client.post("/api/billing/webhook", content=body, headers=headers).status_code == 400


def test_webhook_activates_premium_no_ads_then_cancel(media_server):
    c = new_client()
    uid = user_id_of(c)
    body, headers = signed(event("checkout.session.completed", {
        "id": "cs_test_1", "object": "checkout.session", "client_reference_id": uid,
        "customer_details": {"email": "cliente@example.com"},
        "subscription": sub_object("sub_A", uid)}))
    r = c.post("/api/billing/webhook", content=body, headers=headers)
    assert r.status_code == 200, r.text
    st = c.get("/api/billing/status").json()
    assert st["premium"] and st["subscription"]["access_code"].startswith("VDP-")
    me = c.get("/api/me").json()
    assert me["plan"]["name"] == "premium" and me["ads_per_download"] == 0
    # Premium descarga sin anuncios
    a = analyze(c, media_server, "prem")
    r = c.post("/api/downloads", json={"token": a["token"], "option_id": "v360"})
    assert r.status_code == 201, r.text
    # cancelación -> vuelve a gratuito
    body, headers = signed(event("customer.subscription.deleted", sub_object("sub_A", uid, status="canceled")))
    assert c.post("/api/billing/webhook", content=body, headers=headers).status_code == 200
    assert c.get("/api/me").json()["plan"]["name"] == "free"


def test_payment_failed_suspends_premium():
    c = new_client()
    uid = user_id_of(c)
    for ev in (event("customer.subscription.created", sub_object("sub_B", uid)),
               {"id": "evt_f", "object": "event", "type": "invoice.payment_failed",
                "data": {"object": {"id": "in_1", "object": "invoice", "subscription": "sub_B"}}}):
        body, headers = signed(ev)
        assert c.post("/api/billing/webhook", content=body, headers=headers).status_code == 200
    assert c.get("/api/billing/status").json()["premium"] is False


def test_restore_with_access_code_on_other_device():
    owner = new_client()
    uid = user_id_of(owner)
    body, headers = signed(event("customer.subscription.created", sub_object("sub_C", uid)))
    owner.post("/api/billing/webhook", content=body, headers=headers)
    code = owner.get("/api/billing/status").json()["subscription"]["access_code"]
    phone = new_client()
    assert phone.post("/api/billing/restore", json={"code": "VDP-XXXX-XXXX-XXXX"}).status_code == 404
    r = phone.post("/api/billing/restore", json={"code": code.lower().replace("-", " ")})
    assert r.status_code == 200 and r.json()["premium"]
    # límite de dispositivos (3 en total)
    assert new_client().post("/api/billing/restore", json={"code": code}).status_code == 200
    assert new_client().post("/api/billing/restore", json={"code": code}).status_code == 409


def test_confirm_checkout_fallback(monkeypatch):
    c = new_client()
    uid = user_id_of(c)
    session = {"id": "cs_test_confirm123", "client_reference_id": uid, "status": "complete",
               "customer_details": {"email": "a@example.com"}, "subscription": sub_object("sub_D", uid)}
    monkeypatch.setattr(stripe.checkout.Session, "retrieve", staticmethod(lambda *a, **k: session))
    r = c.post("/api/billing/confirm/cs_test_confirm123")
    assert r.status_code == 200 and r.json()["premium"]
    other = new_client()
    assert other.post("/api/billing/confirm/cs_test_confirm123").status_code == 403


def test_admin_sees_monetization(client):
    from app.main import app
    admin = TestClient(app)
    admin.post("/api/admin/login", json={"password": "admin-test-pass"})
    m = admin.get("/api/admin/stats").json()["monetization"]
    assert m["subscriptions_active"] >= 1 and m["mrr_cents"] == m["subscriptions_active"] * 500
    assert m["ad_gates_completed"] >= 1
    subs = admin.get("/api/admin/subscriptions").json()["items"]
    assert any(s["email"] == "cliente@example.com" for s in subs)
    r = admin.put("/api/admin/settings/monetization", json={"ads_per_download": 3},
                  headers={"X-Requested-With": "vdp"})
    assert r.json()["ads_per_download"] == 3
    admin.put("/api/admin/settings/monetization", json={"ads_per_download": 2}, headers={"X-Requested-With": "vdp"})


def test_migration_adds_column_to_existing_db(tmp_path):
    """Una base de datos de la versión anterior (sin subscription_id) se actualiza sin perder datos."""
    import sqlite3
    from sqlalchemy import create_engine, inspect
    from app.core import db as dbmod
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE users (id VARCHAR(32) PRIMARY KEY, plan VARCHAR(20), created_at DATETIME, "
                "last_seen_at DATETIME, last_ip VARCHAR(64), blocked BOOLEAN, note VARCHAR(255))")
    con.execute("INSERT INTO users (id, plan, blocked) VALUES ('u1', 'premium', 0)")
    con.commit()
    con.close()
    eng = create_engine(f"sqlite:///{path}")
    dbmod.Base.metadata.create_all(eng)
    dbmod._add_missing_columns(eng)
    assert "subscription_id" in {c["name"] for c in inspect(eng).get_columns("users")}
    with eng.connect() as conn:
        assert conn.exec_driver_sql("SELECT plan FROM users WHERE id='u1'").scalar() == "premium"
