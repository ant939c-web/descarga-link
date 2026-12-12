"""Suscripción Premium con PayPal (opción disponible en República Dominicana).

La API de PayPal se simula en memoria (no hay red en las pruebas) reproduciendo sus respuestas
documentadas: crear suscripción, consultarla, cancelarla y verificar firmas de webhook.
"""
import json

import pytest
from fastapi.testclient import TestClient

PLAN = "P-TESTPLAN5USD"
_SEQ = iter(range(1, 10 ** 6))  # los IDs de PayPal son únicos globalmente


class FakePayPal:
    def __init__(self):
        self.subs = {}
        self.calls = []
        self.verify_ok = True
        self.counter = 0

    def __call__(self, method, path, body=None, extra_headers=None):
        from app.services.paypal import PayPalError
        self.calls.append((method, path, body))
        if method == "POST" and path == "/v1/billing/subscriptions":
            sid = f"I-TEST{next(_SEQ):08d}"
            self.subs[sid] = {"id": sid, "plan_id": body["plan_id"], "custom_id": body["custom_id"],
                              "status": "APPROVAL_PENDING"}
            return {"id": sid, "status": "APPROVAL_PENDING", "links": [
                {"rel": "approve", "href": f"https://www.sandbox.paypal.com/webapps/billing/subscriptions?ba_token={sid}"}]}
        if method == "GET" and path.startswith("/v1/billing/subscriptions/"):
            sid = path.rsplit("/", 1)[-1]
            if sid not in self.subs:
                raise PayPalError(404, "RESOURCE_NOT_FOUND")
            return self.subs[sid]
        if method == "POST" and path.endswith("/cancel"):
            sid = path.split("/")[-2]
            self.subs[sid]["status"] = "CANCELLED"
            self.subs[sid].get("billing_info", {}).pop("next_billing_time", None)
            return {}
        if path == "/v1/notifications/verify-webhook-signature":
            return {"verification_status": "SUCCESS" if self.verify_ok else "FAILURE"}
        raise AssertionError(f"llamada inesperada {method} {path}")

    def approve(self, sid, email="cliente@paypal.test"):
        """Simula que el comprador aprobó y PayPal cobró el primer mes."""
        self.subs[sid].update({"status": "ACTIVE", "subscriber": {"email_address": email},
                               "billing_info": {"next_billing_time": "2099-01-15T10:00:00Z",
                                                "last_payment": {"time": "2098-12-15T10:00:00Z"}}})


@pytest.fixture()
def fake(monkeypatch, client):
    from app.core.config import get_settings
    from app.services import paypal
    s = get_settings()
    old = (s.paypal_client_id, s.paypal_client_secret, s.paypal_plan_id, s.paypal_webhook_id, s.stripe_secret_key)
    s.paypal_client_id, s.paypal_client_secret, s.paypal_plan_id, s.paypal_webhook_id = "cid", "secret", PLAN, "WH-1"
    s.stripe_secret_key = ""
    f = FakePayPal()
    monkeypatch.setattr(paypal, "request", f)
    yield f
    (s.paypal_client_id, s.paypal_client_secret, s.paypal_plan_id, s.paypal_webhook_id, s.stripe_secret_key) = old


def new_client():
    from app.main import app
    return TestClient(app, follow_redirects=False)


def subscribe(c, fake):
    r = c.post("/api/billing/checkout")
    assert r.status_code == 200, r.text
    url = r.json()["url"]
    assert url.startswith("https://www.sandbox.paypal.com/")
    sid = url.split("ba_token=")[1]
    return sid


def webhook(c, event, headers_ok=True):
    headers = {"paypal-auth-algo": "SHA256withRSA", "paypal-cert-url": "https://api.sandbox.paypal.com/cert",
               "paypal-transmission-id": "t1", "paypal-transmission-sig": "sig",
               "paypal-transmission-time": "2026-12-12T00:00:00Z"} if headers_ok else {}
    return c.post("/api/billing/paypal/webhook", content=json.dumps(event),
                  headers={**headers, "content-type": "application/json"})


def test_paypal_is_default_provider(fake):
    c = new_client()
    cfg = c.get("/api/billing/status").json()["billing"]
    assert cfg["providers"] == ["paypal"] and cfg["price_cents"] == 500


def test_full_paypal_flow(fake):
    c = new_client()
    sid = subscribe(c, fake)
    body = fake.calls[-1][2]
    assert body["plan_id"] == PLAN and body["application_context"]["return_url"].endswith("/api/billing/paypal/return")
    # aún no aprobado: volver sin pagar no activa Premium
    r = c.get(f"/api/billing/paypal/return?subscription_id={sid}")
    assert r.status_code == 303
    assert c.get("/api/me").json()["plan"]["name"] == "free"
    # aprobado y cobrado
    fake.approve(sid)
    r = c.get(f"/api/billing/paypal/return?subscription_id={sid}")
    assert r.status_code == 303 and r.headers["location"] == "/#/premium?checkout=success"
    st = c.get("/api/billing/status").json()
    assert st["premium"] and st["subscription"]["provider"] == "paypal" and st["subscription"]["can_cancel"]
    me = c.get("/api/me").json()
    assert me["plan"]["name"] == "premium" and me["ads_per_download"] == 0


def test_cannot_claim_someone_elses_subscription(fake):
    owner, thief = new_client(), new_client()
    sid = subscribe(owner, fake)
    fake.approve(sid)
    r = thief.get(f"/api/billing/paypal/return?subscription_id={sid}")
    assert "checkout=error" in r.headers["location"]
    assert thief.get("/api/me").json()["plan"]["name"] == "free"


def test_wrong_plan_rejected(fake):
    c = new_client()
    sid = subscribe(c, fake)
    fake.approve(sid)
    fake.subs[sid]["plan_id"] = "P-CHEAP"
    r = c.get(f"/api/billing/paypal/return?subscription_id={sid}")
    assert "wrong_plan" in r.headers["location"]


def test_cancel_keeps_premium_until_period_end(fake):
    c = new_client()
    sid = subscribe(c, fake)
    fake.approve(sid)
    c.get(f"/api/billing/paypal/return?subscription_id={sid}")
    r = c.post("/api/billing/cancel")
    assert r.status_code == 200
    sub = r.json()["subscription"]
    assert sub["status"] == "canceled" and sub["cancel_at_period_end"] and r.json()["premium"]
    # el webhook de cancelación tampoco quita el periodo ya pagado
    assert webhook(c, {"event_type": "BILLING.SUBSCRIPTION.CANCELLED", "resource": {"id": sid}}).status_code == 200
    assert c.get("/api/billing/status").json()["premium"]


def test_webhook_signature_required_and_state_refetched(fake):
    c = new_client()
    sid = subscribe(c, fake)
    fake.approve(sid)
    c.get(f"/api/billing/paypal/return?subscription_id={sid}")
    # firma inválida
    fake.verify_ok = False
    assert webhook(c, {"event_type": "BILLING.SUBSCRIPTION.SUSPENDED", "resource": {"id": sid}}).status_code == 400
    assert webhook(c, {"event_type": "BILLING.SUBSCRIPTION.SUSPENDED", "resource": {"id": sid}},
                   headers_ok=False).status_code == 400
    fake.verify_ok = True
    # un evento que miente ("suspendida") no cambia nada si PayPal dice que sigue activa
    assert webhook(c, {"event_type": "BILLING.SUBSCRIPTION.SUSPENDED",
                       "resource": {"id": sid, "status": "SUSPENDED"}}).status_code == 200
    assert c.get("/api/billing/status").json()["premium"]
    # pago fallido real -> suspendida en PayPal -> se pierde Premium
    fake.subs[sid]["status"] = "SUSPENDED"
    webhook(c, {"event_type": "BILLING.SUBSCRIPTION.PAYMENT.FAILED", "resource": {"id": sid}})
    assert c.get("/api/billing/status").json()["premium"] is False
    # renovación cobrada -> activa de nuevo
    fake.subs[sid]["status"] = "ACTIVE"
    webhook(c, {"event_type": "PAYMENT.SALE.COMPLETED", "resource": {"id": "SALE1", "billing_agreement_id": sid}})
    assert c.get("/api/billing/status").json()["premium"]


def test_access_code_works_with_paypal(fake):
    c = new_client()
    sid = subscribe(c, fake)
    fake.approve(sid)
    c.get(f"/api/billing/paypal/return?subscription_id={sid}")
    code = c.get("/api/billing/status").json()["subscription"]["access_code"]
    phone = new_client()
    assert phone.post("/api/billing/restore", json={"code": code}).json()["premium"]
    # solo quien pagó puede cancelar
    assert phone.post("/api/billing/cancel").status_code == 403


def test_invalid_return_ids(fake):
    c = new_client()
    for bad in ("", "../admin", "I-" + "A" * 80, "X-123456"):
        r = c.get("/api/billing/paypal/return", params={"subscription_id": bad} if bad else None)
        assert r.status_code in (303, 422) and "success" not in r.headers.get("location", "")
