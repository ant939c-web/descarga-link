"""Suscripción Premium con Paddle (pago directo con tarjeta, sin RNC).

La API de Paddle se simula en memoria (no hay red en las pruebas) reproduciendo sus respuestas documentadas
(transacciones, suscripciones, cancelación, portal). Los webhooks se firman con el mismo HMAC que usa Paddle.
"""
import hashlib
import hmac
import json
import time

import pytest
from fastapi.testclient import TestClient

PRICE = "pri_01testprice5usdmonthly00"
SECRET = "pdl_ntfset_testsecret"
_SEQ = iter(range(1, 10 ** 6))


def pid(prefix):
    return f"{prefix}_01test{next(_SEQ):020d}"


class FakePaddle:
    def __init__(self):
        self.txns, self.subs, self.calls = {}, {}, []

    def __call__(self, method, path, body=None):
        from app.services.paddle import PaddleError
        self.calls.append((method, path, body))
        if method == "POST" and path == "/transactions":
            tid = pid("txn")
            self.txns[tid] = {"id": tid, "status": "ready", "custom_data": body["custom_data"],
                              "items": body["items"], "subscription_id": None}
            return {**self.txns[tid], "checkout": {"url": f"{body['checkout']['url']}?_ptxn={tid}"}}
        if method == "GET" and path.startswith("/transactions/"):
            tid = path.rsplit("/", 1)[-1]
            if tid not in self.txns:
                raise PaddleError(404, "not_found")
            return self.txns[tid]
        if method == "GET" and path.startswith("/subscriptions/"):
            sid = path.rsplit("/", 1)[-1]
            if sid not in self.subs:
                raise PaddleError(404, "not_found")
            return self.subs[sid]
        if method == "POST" and path.endswith("/cancel"):
            sid = path.split("/")[-2]
            self.subs[sid]["scheduled_change"] = {"action": "cancel", "effective_at": "2099-01-15T10:00:00Z"}
            return self.subs[sid]
        if method == "POST" and path.endswith("/portal-sessions"):
            return {"urls": {"general": {"overview": "https://customer-portal.paddle.com/cpl_test"}}}
        raise AssertionError(f"llamada inesperada {method} {path}")

    def pay(self, tid, *, create_subscription=True):
        """Simula que el cliente pagó con tarjeta y Paddle creó la suscripción."""
        txn = self.txns[tid]
        txn["status"] = "completed"
        if create_subscription:
            sid = pid("sub")
            self.subs[sid] = {"id": sid, "status": "active", "customer_id": pid("ctm"),
                              "custom_data": dict(txn["custom_data"]),
                              "items": [{"price": {"id": i["price_id"]}, "quantity": 1} for i in txn["items"]],
                              "current_billing_period": {"starts_at": "2098-12-15T10:00:00Z",
                                                         "ends_at": "2099-01-15T10:00:00Z"},
                              "scheduled_change": None}
            txn["subscription_id"] = sid
            return sid


@pytest.fixture()
def fake(monkeypatch, client):
    from app.core.config import get_settings
    from app.services import paddle
    s = get_settings()
    keys = ("paddle_api_key", "paddle_client_token", "paddle_price_id", "paddle_webhook_secret",
            "paypal_client_id", "stripe_secret_key")
    old = {k: getattr(s, k) for k in keys}
    s.paddle_api_key, s.paddle_client_token, s.paddle_price_id = "pdl_sdbx_apikey", "test_clienttoken", PRICE
    s.paddle_webhook_secret, s.paypal_client_id, s.stripe_secret_key = SECRET, "", ""
    f = FakePaddle()
    monkeypatch.setattr(paddle, "request", f)
    yield f
    for k, v in old.items():
        setattr(s, k, v)


def new_client():
    from app.main import app
    return TestClient(app, follow_redirects=False)


def subscribe(c):
    r = c.post("/api/billing/checkout", json={"provider": "paddle"})
    assert r.status_code == 200, r.text
    url = r.json()["url"]
    assert url.startswith("http://") and "/pagar?_ptxn=txn_" in url
    return url.split("_ptxn=")[1]


def sign(payload: bytes, ts=None, secret=SECRET):
    ts = int(ts or time.time())
    h1 = hmac.new(secret.encode(), f"{ts}:".encode() + payload, hashlib.sha256).hexdigest()
    return f"ts={ts};h1={h1}"


def webhook(c, event, signature=None):
    payload = json.dumps(event).encode()
    return c.post("/api/billing/paddle/webhook", content=payload,
                  headers={"content-type": "application/json",
                           "paddle-signature": signature if signature is not None else sign(payload)})


def test_paddle_listed_and_public_config(fake):
    c = new_client()
    assert c.get("/api/billing/status").json()["billing"]["providers"] == ["paddle"]
    cfg = c.get("/api/billing/paddle/config").json()
    # solo el token público de cliente; nunca la clave de API
    assert cfg == {"enabled": True, "client_token": "test_clienttoken", "environment": "sandbox"}
    assert "pdl_sdbx_apikey" not in json.dumps(cfg)


def test_full_card_flow(fake):
    c = new_client()
    tid = subscribe(c)
    body = fake.calls[-1][2]
    assert body["items"] == [{"price_id": PRICE, "quantity": 1}] and body["custom_data"]["user_id"]
    # sin pagar aún: no se activa nada
    r = c.post(f"/api/billing/paddle/confirm/{tid}")
    assert r.status_code == 409 and r.json()["error"]["code"] == "payment_pending"
    # pagado, pero Paddle todavía no creó la suscripción -> pendiente
    fake.pay(tid, create_subscription=False)
    assert c.post(f"/api/billing/paddle/confirm/{tid}").status_code == 409
    fake.txns.pop(tid)
    tid = subscribe(c)
    fake.pay(tid)
    r = c.post(f"/api/billing/paddle/confirm/{tid}")
    assert r.status_code == 200, r.text
    st = r.json()
    assert st["premium"] and st["subscription"]["provider"] == "paddle"
    assert st["subscription"]["can_cancel"] and st["subscription"]["can_manage"]
    me = c.get("/api/me").json()
    assert me["plan"]["name"] == "premium" and me["ads_per_download"] == 0


def test_cannot_claim_someone_elses_payment(fake):
    owner, thief = new_client(), new_client()
    tid = subscribe(owner)
    fake.pay(tid)
    r = thief.post(f"/api/billing/paddle/confirm/{tid}")
    assert r.status_code == 403
    assert thief.get("/api/me").json()["plan"]["name"] == "free"


def test_wrong_price_rejected(fake):
    c = new_client()
    tid = subscribe(c)
    sid = fake.pay(tid)
    fake.subs[sid]["items"] = [{"price": {"id": "pri_01cheapprice0000000000000"}}]
    r = c.post(f"/api/billing/paddle/confirm/{tid}")
    assert r.status_code == 400 and r.json()["error"]["code"] == "wrong_plan"
    assert c.get("/api/me").json()["plan"]["name"] == "free"


def test_invalid_ids_rejected(fake):
    c = new_client()
    for bad in ("sub_01test00000000000000000001", "txn_../../admin", "txn_" + "a" * 80, "TXN_ABCDEFGHIJKLMNOPQRSTUV"):
        r = c.post(f"/api/billing/paddle/confirm/{bad}")
        assert r.status_code in (400, 404, 405), (bad, r.status_code)
    assert not any(path.startswith("/transactions/") for _, path, _ in fake.calls)


def test_cancel_keeps_premium_until_period_end_and_portal(fake):
    c = new_client()
    tid = subscribe(c)
    sid = fake.pay(tid)
    c.post(f"/api/billing/paddle/confirm/{tid}")
    assert c.post("/api/billing/portal").json()["url"].startswith("https://customer-portal.paddle.com/")
    r = c.post("/api/billing/cancel")
    assert r.status_code == 200, r.text
    st = r.json()
    assert st["premium"] and st["subscription"]["cancel_at_period_end"] and not st["subscription"]["can_cancel"]
    assert ("POST", f"/subscriptions/{sid}/cancel", {"effective_from": "next_billing_period"}) in fake.calls
    # cuando termina el periodo Paddle la marca como cancelada -> se pierde Premium
    fake.subs[sid]["status"] = "canceled"
    assert webhook(c, {"event_type": "subscription.canceled", "data": {"id": sid}}).status_code == 200
    assert c.get("/api/billing/status").json()["premium"] is False


def test_webhook_signature_and_refetch(fake):
    c = new_client()
    tid = subscribe(c)
    sid = fake.pay(tid)
    c.post(f"/api/billing/paddle/confirm/{tid}")
    ev = {"event_type": "subscription.past_due", "data": {"id": sid, "status": "past_due"}}
    payload = json.dumps(ev).encode()
    # firma ausente, incorrecta, con otro secreto o caducada (reenvío)
    assert webhook(c, ev, signature="").status_code == 400
    assert webhook(c, ev, signature="ts=1;h1=abc").status_code == 400
    assert webhook(c, ev, signature=sign(payload, secret="otro")).status_code == 400
    assert webhook(c, ev, signature=sign(payload, ts=time.time() - 3600)).status_code == 400
    # el evento dice "past_due" pero Paddle dice que sigue activa -> no cambia nada
    assert webhook(c, ev).status_code == 200
    assert c.get("/api/billing/status").json()["premium"]
    # pago fallido real
    fake.subs[sid]["status"] = "past_due"
    webhook(c, {"event_type": "subscription.past_due", "data": {"id": sid}})
    assert c.get("/api/billing/status").json()["premium"] is False
    # renovación cobrada
    fake.subs[sid]["status"] = "active"
    webhook(c, {"event_type": "transaction.completed", "data": {"id": tid, "subscription_id": sid}})
    assert c.get("/api/billing/status").json()["premium"]


def test_webhook_activates_without_return(fake):
    """Si el cliente cierra la pestaña tras pagar, el webhook activa Premium igualmente."""
    c = new_client()
    tid = subscribe(c)
    sid = fake.pay(tid)
    assert webhook(c, {"event_type": "subscription.created", "data": {"id": sid}}).status_code == 200
    st = c.get("/api/billing/status").json()
    assert st["premium"] and st["subscription"]["provider"] == "paddle"


def test_access_code_and_owner_only_actions(fake):
    c = new_client()
    tid = subscribe(c)
    fake.pay(tid)
    c.post(f"/api/billing/paddle/confirm/{tid}")
    code = c.get("/api/billing/status").json()["subscription"]["access_code"]
    phone = new_client()
    st = phone.post("/api/billing/restore", json={"code": code}).json()
    assert st["premium"] and not st["subscription"]["can_cancel"] and not st["subscription"]["can_manage"]
    assert phone.post("/api/billing/cancel").status_code == 403
    assert phone.post("/api/billing/portal").status_code == 403


def test_pay_page_csp_allows_only_paddle(fake):
    c = new_client()
    r = c.get("/pagar?_ptxn=txn_01test00000000000000000001")
    assert r.status_code == 200 and "cdn.paddle.com/paddle/v2/paddle.js" in r.text
    csp = r.headers["content-security-policy"]
    assert "script-src 'self' https://cdn.paddle.com;" in csp and "frame-ancestors 'none'" in csp
    # el resto del sitio sigue sin permitir scripts externos
    assert "paddle" not in c.get("/").headers["content-security-policy"]


def test_paypal_and_paddle_together(fake, monkeypatch):
    from app.core.config import get_settings
    s = get_settings()
    monkeypatch.setattr(s, "paypal_client_id", "cid")
    monkeypatch.setattr(s, "paypal_client_secret", "secret")
    monkeypatch.setattr(s, "paypal_plan_id", "P-TEST")
    c = new_client()
    assert c.get("/api/billing/status").json()["billing"]["providers"] == ["paypal", "paddle"]
    assert "/pagar?_ptxn=" in c.post("/api/billing/checkout", json={"provider": "paddle"}).json()["url"]
