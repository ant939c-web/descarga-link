"""Suscripciones Premium con PayPal (API REST v1/billing).

Flujo:
1. `create_subscription` → PayPal devuelve un enlace de aprobación; el usuario paga en PayPal
   (con su cuenta o con tarjeta como invitado).
2. PayPal redirige a /api/billing/paypal/return?subscription_id=I-... → se consulta la suscripción en la
   API (fuente de verdad), se comprueba que sea de nuestro plan y de este usuario, y se activa Premium.
3. Los webhooks de PayPal se verifican con /v1/notifications/verify-webhook-signature y, además, siempre
   se vuelve a consultar la suscripción en la API antes de cambiar nada.
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.config import get_settings
from ..core.db import Subscription, User, utcnow
from .errors import FriendlyError, log_error, logger

STATUS_MAP = {"ACTIVE": "active", "APPROVAL_PENDING": "incomplete", "APPROVED": "incomplete",
              "SUSPENDED": "past_due", "CANCELLED": "canceled", "EXPIRED": "canceled"}
WEBHOOK_EVENTS = {"BILLING.SUBSCRIPTION.ACTIVATED", "BILLING.SUBSCRIPTION.UPDATED", "BILLING.SUBSCRIPTION.CANCELLED",
                  "BILLING.SUBSCRIPTION.SUSPENDED", "BILLING.SUBSCRIPTION.EXPIRED", "BILLING.SUBSCRIPTION.RE-ACTIVATED",
                  "BILLING.SUBSCRIPTION.PAYMENT.FAILED", "PAYMENT.SALE.COMPLETED"}


class PayPalError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"PayPal {status}: {body[:500]}")
        self.status = status


def enabled() -> bool:
    s = get_settings()
    return bool(s.paypal_client_id and s.paypal_client_secret and s.paypal_plan_id)


def api_base() -> str:
    return "https://api-m.paypal.com" if get_settings().paypal_mode == "live" else "https://api-m.sandbox.paypal.com"


_token: dict = {"value": None, "exp": 0.0}
_token_lock = threading.Lock()


def _http(method: str, path: str, *, body=None, headers=None, form: dict | None = None, timeout=20) -> dict:
    url = api_base() + path
    data = None
    hdrs = {"Accept": "application/json", **(headers or {})}
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        hdrs["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raise PayPalError(e.code, e.read().decode(errors="ignore"))
    except OSError as e:
        raise PayPalError(0, str(e))


def _access_token() -> str:
    s = get_settings()
    with _token_lock:
        if _token["value"] and time.time() < _token["exp"] - 60:
            return _token["value"]
        basic = base64.b64encode(f"{s.paypal_client_id}:{s.paypal_client_secret}".encode()).decode()
        data = _http("POST", "/v1/oauth2/token", form={"grant_type": "client_credentials"},
                     headers={"Authorization": f"Basic {basic}"})
        _token["value"], _token["exp"] = data["access_token"], time.time() + int(data.get("expires_in", 3000))
        return _token["value"]


def request(method: str, path: str, body=None, extra_headers=None) -> dict:
    """Llamada autenticada a la API de PayPal (se sustituye en las pruebas)."""
    if not enabled():
        raise FriendlyError("billing_disabled", "PayPal no está configurado en este servidor.", 503)
    headers = {"Authorization": f"Bearer {_access_token()}", **(extra_headers or {})}
    return _http(method, path, body=body, headers=headers)


# ------------------------------------------------------------------ suscripciones
def create_subscription(user: User) -> str:
    s = get_settings()
    base = s.public_base_url.rstrip("/")
    try:
        data = request("POST", "/v1/billing/subscriptions", {
            "plan_id": s.paypal_plan_id,
            "custom_id": user.id,
            "application_context": {
                "brand_name": s.app_name[:127],
                "locale": "es-DO",
                "shipping_preference": "NO_SHIPPING",
                "user_action": "SUBSCRIBE_NOW",
                "return_url": f"{base}/api/billing/paypal/return",
                "cancel_url": f"{base}/#/premium?checkout=cancel",
            },
        }, extra_headers={"PayPal-Request-Id": f"vdp-{user.id}-{int(time.time() // 60)}"})
    except PayPalError as e:
        log_error("billing", "PayPal: no se pudo crear la suscripción", detail=str(e), user_id=user.id)
        raise FriendlyError("billing_error", "No se pudo iniciar el pago con PayPal. Intenta de nuevo.", 502)
    link = next((l["href"] for l in data.get("links", []) if l.get("rel") in ("approve", "payer-action")), None)
    if not link:
        raise FriendlyError("billing_error", "PayPal no devolvió el enlace de pago.", 502)
    return link


def _parse_time(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(dt.timezone.utc).replace(tzinfo=None)
    except ValueError:
        return None


def fetch(subscription_id: str) -> dict:
    try:
        return request("GET", f"/v1/billing/subscriptions/{urllib.parse.quote(subscription_id)}")
    except PayPalError as e:
        if e.status == 404:
            raise FriendlyError("not_found", "Suscripción de PayPal no encontrada.", 404)
        log_error("billing", "PayPal: no se pudo consultar la suscripción", detail=str(e))
        raise FriendlyError("billing_error", "No se pudo consultar PayPal. Intenta de nuevo.", 502)


def apply(db: Session, data: dict, *, expected_user_id: str | None = None) -> Subscription:
    """Sincroniza nuestra Subscription con los datos REALES de la API de PayPal."""
    from .billing import new_access_code
    s = get_settings()
    if data.get("plan_id") != s.paypal_plan_id:
        raise FriendlyError("wrong_plan", "La suscripción no corresponde al plan Premium.", 400)
    user_id = data.get("custom_id")
    if expected_user_id and user_id != expected_user_id:
        raise FriendlyError("forbidden", "Esta suscripción no pertenece a este navegador.", 403)
    sid = data["id"]
    sub = db.scalar(select(Subscription).where(Subscription.provider == "paypal",
                                               Subscription.provider_subscription_id == sid))
    if sub is None:
        if not user_id or not db.get(User, user_id):
            raise FriendlyError("unknown_user", "Suscripción sin usuario asociado.", 400)
        sub = Subscription(owner_user_id=user_id, provider="paypal", provider_subscription_id=sid,
                           access_code=new_access_code())
        db.add(sub)
    status = STATUS_MAP.get(data.get("status", ""), "incomplete")
    billing_info = data.get("billing_info") or {}
    next_billing = _parse_time(billing_info.get("next_billing_time"))
    last_payment = _parse_time((billing_info.get("last_payment") or {}).get("time"))
    period_end = next_billing or (last_payment + dt.timedelta(days=31) if last_payment else None)
    if status == "canceled" and data.get("status") == "CANCELLED":
        # PayPal no informa el próximo cobro de una suscripción cancelada: se respeta el periodo ya pagado
        period_end = sub.current_period_end or period_end
        sub.cancel_at_period_end = True
    elif status == "active":
        sub.cancel_at_period_end = False
    if data.get("status") == "EXPIRED":
        sub.cancel_at_period_end = False
    sub.status = status
    sub.current_period_end = period_end or sub.current_period_end
    sub.email = ((data.get("subscriber") or {}).get("email_address")) or sub.email
    sub.updated_at = utcnow()
    db.flush()
    owner = db.get(User, sub.owner_user_id)
    if owner and owner.subscription_id != sub.id:
        owner.subscription_id = sub.id
    return sub


def confirm_return(db: Session, user: User, subscription_id: str) -> Subscription:
    sub = apply(db, fetch(subscription_id), expected_user_id=user.id)
    db.commit()
    return sub


def cancel(db: Session, user: User) -> None:
    sub = db.get(Subscription, user.subscription_id) if user.subscription_id else None
    if not sub or sub.provider != "paypal" or sub.owner_user_id != user.id:
        raise FriendlyError("no_subscription", "Solo quien pagó puede cancelar desde este navegador.", 403)
    try:
        request("POST", f"/v1/billing/subscriptions/{urllib.parse.quote(sub.provider_subscription_id)}/cancel",
                {"reason": "Cancelada por el usuario desde Video Downloader Pro"})
    except PayPalError as e:
        if e.status != 422:  # 422 = ya estaba cancelada
            log_error("billing", "PayPal: no se pudo cancelar", detail=str(e), user_id=user.id)
            raise FriendlyError("billing_error", "No se pudo cancelar en PayPal. Intenta de nuevo.", 502)
    sub.status, sub.cancel_at_period_end, sub.updated_at = "canceled", True, utcnow()
    db.commit()


# ------------------------------------------------------------------ webhooks
def _verify_signature(headers, event: dict) -> bool:
    s = get_settings()
    if not s.paypal_webhook_id:
        return False
    body = {
        "auth_algo": headers.get("paypal-auth-algo"),
        "cert_url": headers.get("paypal-cert-url"),
        "transmission_id": headers.get("paypal-transmission-id"),
        "transmission_sig": headers.get("paypal-transmission-sig"),
        "transmission_time": headers.get("paypal-transmission-time"),
        "webhook_id": s.paypal_webhook_id,
        "webhook_event": event,
    }
    if not all(body.values()):
        return False
    try:
        result = request("POST", "/v1/notifications/verify-webhook-signature", body)
    except PayPalError as e:
        log_error("billing", "PayPal: error verificando webhook", detail=str(e))
        return False
    return result.get("verification_status") == "SUCCESS"


def handle_webhook(db: Session, payload: bytes, headers) -> dict:
    try:
        event = json.loads(payload)
    except ValueError:
        raise FriendlyError("bad_payload", "Contenido inválido.", 400)
    if not _verify_signature(headers, event):
        raise FriendlyError("bad_signature", "Firma de PayPal inválida.", 400)
    etype = event.get("event_type", "")
    if etype not in WEBHOOK_EVENTS:
        return {"received": True, "ignored": etype}
    resource = event.get("resource") or {}
    sid = resource.get("billing_agreement_id") if etype == "PAYMENT.SALE.COMPLETED" else resource.get("id")
    if sid:
        # Nunca se confía en el contenido del evento: se consulta el estado real en PayPal.
        apply(db, fetch(sid))
        db.commit()
    logger.info("Webhook de PayPal procesado: %s", etype)
    return {"received": True, "type": etype}
