"""Suscripciones Premium con Paddle Billing (pago directo con tarjeta).

Paddle actúa como "Merchant of Record": cobra al cliente, gestiona impuestos y te paga a ti.
Se puede registrar como persona individual (cédula/pasaporte + comprobante de domicilio), sin RNC.

Flujo:
1. `create_checkout` crea una transacción en la API de Paddle con `custom_data.user_id` y devuelve la
   URL de pago `/pagar?_ptxn=txn_...` (página propia que carga Paddle.js y abre el formulario de tarjeta).
2. Al completar el pago, la página vuelve a `/#/premium?checkout=success&txn=txn_...` y el navegador llama
   a `/api/billing/paddle/confirm/{txn}`: se consulta la transacción y la suscripción en la API (fuente de
   verdad), se comprueba que sean de este usuario y del precio Premium, y se activa Premium.
3. Los webhooks se verifican con la firma HMAC `Paddle-Signature` y, además, siempre se vuelve a consultar
   la suscripción en la API antes de cambiar nada.

Este servidor nunca ve datos de tarjeta: el formulario lo sirve Paddle en su propio iframe.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.config import get_settings
from ..core.db import Subscription, User, utcnow
from .errors import FriendlyError, log_error, logger

ID_RE = re.compile(r"(txn|sub|ctm)_[a-z0-9]{20,40}")
STATUS_MAP = {"active": "active", "trialing": "trialing", "past_due": "past_due", "paused": "past_due",
              "canceled": "canceled"}
WEBHOOK_EVENTS = {"subscription.created", "subscription.activated", "subscription.updated",
                  "subscription.canceled", "subscription.past_due", "subscription.paused",
                  "subscription.resumed", "subscription.trialing", "transaction.completed"}
SIGNATURE_TOLERANCE = 300  # segundos


class PaddleError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"Paddle {status}: {body[:500]}")
        self.status = status


def enabled() -> bool:
    s = get_settings()
    return bool(s.paddle_api_key and s.paddle_client_token and s.paddle_price_id)


def api_base() -> str:
    return ("https://api.paddle.com" if get_settings().paddle_environment == "production"
            else "https://sandbox-api.paddle.com")


def public_config() -> dict:
    s = get_settings()
    return {"enabled": enabled(), "client_token": s.paddle_client_token if enabled() else "",
            "environment": "production" if s.paddle_environment == "production" else "sandbox"}


def _http(method: str, path: str, body=None, timeout=20) -> dict:
    s = get_settings()
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(api_base() + path, data=data, method=method, headers={
        "Authorization": f"Bearer {s.paddle_api_key}", "Accept": "application/json",
        "Content-Type": "application/json", "Paddle-Version": "1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raise PaddleError(e.code, e.read().decode(errors="ignore"))
    except OSError as e:
        raise PaddleError(0, str(e))


def request(method: str, path: str, body=None) -> dict:
    """Llamada autenticada a la API de Paddle; devuelve `data` (se sustituye en las pruebas)."""
    if not enabled():
        raise FriendlyError("billing_disabled", "El pago con tarjeta no está configurado en este servidor.", 503)
    return _http(method, path, body).get("data") or {}


def _check_id(value: str, prefix: str) -> str:
    if not value or not ID_RE.fullmatch(value) or not value.startswith(prefix + "_"):
        raise FriendlyError("invalid_request", "Identificador de pago no válido.", 400)
    return value


# ------------------------------------------------------------------ checkout
def create_checkout(user: User) -> str:
    s = get_settings()
    base = s.public_base_url.rstrip("/")
    try:
        txn = request("POST", "/transactions", {
            "items": [{"price_id": s.paddle_price_id, "quantity": 1}],
            "custom_data": {"user_id": user.id},
            "checkout": {"url": f"{base}/pagar"},
        })
    except PaddleError as e:
        log_error("billing", "Paddle: no se pudo crear la transacción", detail=str(e), user_id=user.id)
        raise FriendlyError("billing_error", "No se pudo iniciar el pago con tarjeta. Intenta de nuevo.", 502)
    url = (txn.get("checkout") or {}).get("url")
    if not url or not txn.get("id"):
        raise FriendlyError("billing_error", "Paddle no devolvió el enlace de pago.", 502)
    # Por seguridad, solo se redirige a nuestra propia página de pago.
    return f"{base}/pagar?_ptxn={urllib.parse.quote(txn['id'])}"


def _parse_time(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(dt.timezone.utc).replace(tzinfo=None)
    except ValueError:
        return None


def _get(path: str, what: str) -> dict:
    try:
        return request("GET", path)
    except PaddleError as e:
        if e.status == 404:
            raise FriendlyError("not_found", f"{what} de Paddle no encontrada.", 404)
        log_error("billing", f"Paddle: no se pudo consultar {what.lower()}", detail=str(e))
        raise FriendlyError("billing_error", "No se pudo consultar Paddle. Intenta de nuevo.", 502)


def fetch_subscription(subscription_id: str) -> dict:
    return _get(f"/subscriptions/{_check_id(subscription_id, 'sub')}", "Suscripción")


def fetch_transaction(transaction_id: str) -> dict:
    return _get(f"/transactions/{_check_id(transaction_id, 'txn')}", "Transacción")


def apply(db: Session, data: dict, *, expected_user_id: str | None = None) -> Subscription:
    """Sincroniza nuestra Subscription con los datos REALES de la API de Paddle."""
    from .billing import new_access_code
    s = get_settings()
    prices = {((i.get("price") or {}).get("id")) for i in data.get("items") or []}
    if s.paddle_price_id not in prices:
        raise FriendlyError("wrong_plan", "La suscripción no corresponde al plan Premium.", 400)
    user_id = (data.get("custom_data") or {}).get("user_id")
    if expected_user_id and user_id != expected_user_id:
        raise FriendlyError("forbidden", "Esta suscripción no pertenece a este navegador.", 403)
    sid = data["id"]
    sub = db.scalar(select(Subscription).where(Subscription.provider == "paddle",
                                               Subscription.provider_subscription_id == sid))
    if sub is None:
        if not user_id or not db.get(User, user_id):
            raise FriendlyError("unknown_user", "Suscripción sin usuario asociado.", 400)
        sub = Subscription(owner_user_id=user_id, provider="paddle", provider_subscription_id=sid,
                           access_code=new_access_code())
        db.add(sub)
    sub.status = STATUS_MAP.get(data.get("status", ""), "incomplete")
    change = data.get("scheduled_change") or {}
    # Paddle mantiene la suscripción "active" hasta el final del periodo pagado y deja un cambio programado.
    sub.cancel_at_period_end = sub.status == "active" and change.get("action") == "cancel"
    period_end = _parse_time((data.get("current_billing_period") or {}).get("ends_at"))
    sub.current_period_end = period_end or sub.current_period_end
    sub.provider_customer_id = data.get("customer_id") or sub.provider_customer_id
    sub.updated_at = utcnow()
    db.flush()
    owner = db.get(User, sub.owner_user_id)
    if owner and owner.subscription_id != sub.id:
        owner.subscription_id = sub.id
    return sub


def confirm(db: Session, user: User, transaction_id: str) -> Subscription:
    """Al volver del pago: verifica la transacción y activa Premium si ya existe la suscripción."""
    txn = fetch_transaction(transaction_id)
    if (txn.get("custom_data") or {}).get("user_id") != user.id:
        raise FriendlyError("forbidden", "Este pago no pertenece a este navegador.", 403)
    if not txn.get("subscription_id"):
        if txn.get("status") in ("paid", "completed", "billed"):
            raise FriendlyError("payment_pending", "Estamos confirmando tu pago; espera unos segundos.", 409)
        raise FriendlyError("payment_pending", "El pago aún no se ha completado.", 409)
    sub = apply(db, fetch_subscription(txn["subscription_id"]), expected_user_id=user.id)
    db.commit()
    return sub


def cancel(db: Session, user: User) -> None:
    sub = db.get(Subscription, user.subscription_id) if user.subscription_id else None
    if not sub or sub.provider != "paddle" or sub.owner_user_id != user.id:
        raise FriendlyError("no_subscription", "Solo quien pagó puede cancelar desde este navegador.", 403)
    try:
        data = request("POST", f"/subscriptions/{_check_id(sub.provider_subscription_id, 'sub')}/cancel",
                       {"effective_from": "next_billing_period"})
    except PaddleError as e:
        log_error("billing", "Paddle: no se pudo cancelar", detail=str(e), user_id=user.id)
        raise FriendlyError("billing_error", "No se pudo cancelar en Paddle. Intenta de nuevo.", 502)
    if data.get("id"):
        apply(db, data)
    db.commit()


def portal_url(sub: Subscription) -> str:
    """Portal de cliente de Paddle (cambiar tarjeta, ver facturas, cancelar)."""
    if not sub.provider_customer_id:
        raise FriendlyError("no_subscription", "No hay una suscripción para administrar.", 404)
    try:
        data = request("POST", f"/customers/{_check_id(sub.provider_customer_id, 'ctm')}/portal-sessions",
                       {"subscription_ids": [sub.provider_subscription_id]})
    except PaddleError as e:
        log_error("billing", "Paddle: no se pudo abrir el portal", detail=str(e))
        raise FriendlyError("billing_error", "No se pudo abrir la administración de la suscripción.", 502)
    url = ((data.get("urls") or {}).get("general") or {}).get("overview")
    if not url or not url.startswith("https://"):
        raise FriendlyError("billing_error", "Paddle no devolvió el enlace del portal.", 502)
    return url


# ------------------------------------------------------------------ webhooks
def verify_signature(payload: bytes, header: str | None, *, now: float | None = None) -> bool:
    secret = get_settings().paddle_webhook_secret
    if not secret or not header:
        return False
    pairs = [p.strip().split("=", 1) for p in header.split(";") if "=" in p]
    ts = next((v for k, v in pairs if k == "ts"), "")
    signatures = [v for k, v in pairs if k == "h1"]
    if not ts.isdigit() or not signatures:
        return False
    if abs((now or time.time()) - int(ts)) > SIGNATURE_TOLERANCE:
        return False  # protege contra reenvíos de notificaciones antiguas
    expected = hmac.new(secret.encode(), f"{ts}:".encode() + payload, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, sig) for sig in signatures)


def handle_webhook(db: Session, payload: bytes, signature: str | None) -> dict:
    if not get_settings().paddle_webhook_secret:
        raise FriendlyError("billing_disabled", "Webhook no configurado.", 503)
    if not verify_signature(payload, signature):
        raise FriendlyError("bad_signature", "Firma de Paddle inválida.", 400)
    try:
        event = json.loads(payload)
    except ValueError:
        raise FriendlyError("bad_payload", "Contenido inválido.", 400)
    etype = event.get("event_type", "")
    if etype not in WEBHOOK_EVENTS:
        return {"received": True, "ignored": etype}
    data = event.get("data") or {}
    sid = data.get("subscription_id") if etype.startswith("transaction.") else data.get("id")
    if sid:
        # Nunca se confía en el contenido del evento: se consulta el estado real en Paddle.
        apply(db, fetch_subscription(sid))
        db.commit()
    logger.info("Webhook de Paddle procesado: %s", etype)
    return {"received": True, "type": etype}
