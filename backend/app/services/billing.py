"""Suscripción Premium: punto común para PayPal, Paddle (tarjeta) y Stripe.

- El pago se hace en la página segura de Stripe: este servidor nunca ve datos de tarjeta.
- Como los usuarios son anónimos (cookie), al pagar se genera un CÓDIGO DE ACCESO que permite
  restaurar Premium en otro navegador o dispositivo (máximo MAX_DEVICES).
- El estado se sincroniza por webhook y, como respaldo, al volver de Checkout.
"""
from __future__ import annotations

import datetime as dt
import secrets

import stripe
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..core.config import get_settings
from ..core.db import Subscription, User, utcnow
from .errors import FriendlyError, log_error, logger

MAX_DEVICES = 3
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # sin 0/O/1/I para evitar confusiones


def stripe_enabled() -> bool:
    return bool(get_settings().stripe_secret_key)


def enabled() -> bool:
    from . import paddle, paypal
    return stripe_enabled() or paypal.enabled() or paddle.enabled()


def _client():
    s = get_settings()
    if not s.stripe_secret_key:
        raise FriendlyError("billing_disabled", "Los pagos no están configurados en este servidor.", 503)
    stripe.api_key = s.stripe_secret_key
    return stripe


def new_access_code() -> str:
    raw = "".join(secrets.choice(_ALPHABET) for _ in range(12))
    return f"VDP-{raw[:4]}-{raw[4:8]}-{raw[8:]}"


def public_config() -> dict:
    from . import paddle, paypal
    s = get_settings()
    if s.desktop:  # en la app no se cobra: se compra en la web y se activa con el código
        return {"enabled": False, "providers": [], "price_cents": s.premium_price_cents,
                "currency": s.premium_currency, "interval": "month", "desktop": True}
    providers = ((["paypal"] if paypal.enabled() else []) + (["paddle"] if paddle.enabled() else [])
                 + (["stripe"] if stripe_enabled() else []))
    return {"enabled": bool(providers), "providers": providers, "price_cents": s.premium_price_cents,
            "currency": s.premium_currency, "interval": "month"}


# ------------------------------------------------------------------ estado
def active_subscription(db: Session, user: User) -> Subscription | None:
    if not user.subscription_id:
        return None
    sub = db.get(Subscription, user.subscription_id)
    return sub if sub and sub.is_active() else None


def is_premium(db: Session, user: User) -> bool:
    if get_settings().desktop:
        from ..desktop import license as lic  # la app valida el código de acceso contra la web
        return lic.is_active()
    return user.plan == "premium" or active_subscription(db, user) is not None


def status_for(db: Session, user: User) -> dict:
    sub = db.get(Subscription, user.subscription_id) if user.subscription_id else None
    out = {"premium": is_premium(db, user), "manual": user.plan == "premium", "subscription": None,
           "billing": public_config()}
    if sub:
        out["subscription"] = {
            "status": sub.status, "active": sub.is_active(),
            "current_period_end": sub.current_period_end.isoformat() + "Z" if sub.current_period_end else None,
            "cancel_at_period_end": sub.cancel_at_period_end,
            "access_code": sub.access_code,
            "provider": sub.provider or "stripe",
            "is_owner": sub.owner_user_id == user.id,
            "can_manage": ((sub.provider or "stripe") == "stripe" and bool(sub.stripe_customer_id))
                          or (sub.provider == "paddle" and bool(sub.provider_customer_id)
                              and sub.owner_user_id == user.id),
            "can_cancel": sub.provider in ("paypal", "paddle") and sub.owner_user_id == user.id
                          and sub.status == "active" and not sub.cancel_at_period_end,
        }
    return out


# ------------------------------------------------------------------ checkout
def create_checkout(db: Session, user: User, provider: str | None = None) -> str:
    from . import paddle, paypal
    s = get_settings()
    if is_premium(db, user):
        raise FriendlyError("already_premium", "Ya tienes Premium activo.", 409)
    provider = provider or ("paypal" if paypal.enabled() else "paddle" if paddle.enabled() else "stripe")
    if provider == "paddle":
        if not paddle.enabled():
            raise FriendlyError("billing_disabled", "El pago con tarjeta no está configurado en este servidor.", 503)
        return paddle.create_checkout(user)
    if provider == "paypal":
        if not paypal.enabled():
            raise FriendlyError("billing_disabled", "PayPal no está configurado en este servidor.", 503)
        return paypal.create_subscription(user)
    st = _client()
    line_item = ({"price": s.stripe_price_id, "quantity": 1} if s.stripe_price_id else {
        "price_data": {"currency": s.premium_currency, "unit_amount": s.premium_price_cents,
                       "recurring": {"interval": "month"},
                       "product_data": {"name": f"{s.app_name} Premium",
                                        "description": "Descargas sin anuncios, más resolución y prioridad."}},
        "quantity": 1})
    base = s.public_base_url.rstrip("/")
    try:
        session = st.checkout.Session.create(
            mode="subscription",
            line_items=[line_item],
            client_reference_id=user.id,
            metadata={"user_id": user.id},
            subscription_data={"metadata": {"user_id": user.id}},
            allow_promotion_codes=True,
            success_url=f"{base}/#/premium?checkout=success&session_id={{CHECKOUT_SESSION_ID}}",
            cancel_url=f"{base}/#/premium?checkout=cancel",
        )
    except stripe.StripeError as e:
        log_error("billing", "No se pudo crear la sesión de pago", detail=str(e), user_id=user.id)
        raise FriendlyError("billing_error", "No se pudo iniciar el pago. Intenta de nuevo.", 502)
    return session.url


def _plain(obj):
    """Convierte objetos de stripe-python (v8+ ya no se comportan como dict) a dict simple."""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if hasattr(obj, "to_dict"):
        return obj.to_dict()
    return obj


def _ts(value) -> dt.datetime | None:
    return dt.datetime.fromtimestamp(int(value), dt.timezone.utc).replace(tzinfo=None) if value else None


def _period_end(sub_obj) -> dt.datetime | None:
    # Desde 2025 la fecha de fin está en cada ítem de la suscripción; antes, en la suscripción.
    end = sub_obj.get("current_period_end")
    if not end:
        items = (sub_obj.get("items") or {}).get("data") or []
        end = max((i.get("current_period_end") or 0 for i in items), default=0) or None
    return _ts(end)


def _apply_subscription_object(db: Session, sub_obj, *, user_id: str | None = None,
                               email: str | None = None) -> Subscription:
    """Crea o actualiza nuestra Subscription a partir del objeto de Stripe."""
    sid = sub_obj["id"]
    sub = db.scalar(select(Subscription).where(Subscription.stripe_subscription_id == sid))
    user_id = user_id or (sub_obj.get("metadata") or {}).get("user_id")
    if sub is None:
        if not user_id:
            raise ValueError("suscripción sin usuario asociado")
        sub = Subscription(owner_user_id=user_id, provider="stripe", stripe_subscription_id=sid,
                           access_code=new_access_code())
        db.add(sub)
    sub.stripe_customer_id = sub_obj.get("customer") or sub.stripe_customer_id
    sub.status = sub_obj.get("status") or sub.status
    sub.current_period_end = _period_end(sub_obj) or sub.current_period_end
    sub.cancel_at_period_end = bool(sub_obj.get("cancel_at_period_end"))
    sub.email = email or sub.email
    sub.updated_at = utcnow()
    db.flush()
    owner = db.get(User, sub.owner_user_id)
    if owner and owner.subscription_id != sub.id:
        owner.subscription_id = sub.id
    return sub


def confirm_checkout(db: Session, user: User, session_id: str) -> dict:
    """Respaldo del webhook: al volver de Stripe, consulta la sesión y activa Premium."""
    st = _client()
    try:
        session = st.checkout.Session.retrieve(session_id, expand=["subscription"])
    except stripe.StripeError:
        raise FriendlyError("billing_error", "No se pudo confirmar el pago.", 502)
    session = _plain(session)
    if session.get("client_reference_id") != user.id:
        raise FriendlyError("forbidden", "Esta sesión de pago no pertenece a este navegador.", 403)
    if session.get("status") != "complete" or not session.get("subscription"):
        raise FriendlyError("payment_pending", "El pago aún no se ha completado.", 409)
    sub_obj = session["subscription"]
    if isinstance(sub_obj, str):
        sub_obj = _plain(st.Subscription.retrieve(sub_obj))
    email = (session.get("customer_details") or {}).get("email")
    _apply_subscription_object(db, sub_obj, user_id=user.id, email=email)
    db.commit()
    return status_for(db, user)


def portal_url(db: Session, user: User) -> str:
    sub = db.get(Subscription, user.subscription_id) if user.subscription_id else None
    if sub and sub.provider == "paddle":
        from . import paddle
        if sub.owner_user_id != user.id:
            raise FriendlyError("no_subscription", "Solo quien pagó puede administrar la suscripción.", 403)
        return paddle.portal_url(sub)
    if not sub or not sub.stripe_customer_id:
        raise FriendlyError("no_subscription", "No hay una suscripción para administrar.", 404)
    st = _client()
    try:
        portal = st.billing_portal.Session.create(customer=sub.stripe_customer_id,
                                                  return_url=get_settings().public_base_url.rstrip("/") + "/#/premium")
    except stripe.StripeError as e:
        log_error("billing", "No se pudo abrir el portal", detail=str(e), user_id=user.id)
        raise FriendlyError("billing_error", "No se pudo abrir la administración de la suscripción.", 502)
    return portal.url


def cancel(db: Session, user: User) -> None:
    from . import paddle, paypal
    sub = db.get(Subscription, user.subscription_id) if user.subscription_id else None
    if sub and sub.provider == "paddle":
        paddle.cancel(db, user)
    else:
        paypal.cancel(db, user)


def restore(db: Session, user: User, code: str) -> dict:
    import re
    raw = re.sub(r"[^A-Z0-9]", "", code.upper())
    raw = raw[3:] if raw.startswith("VDP") and len(raw) == 15 else raw
    code = f"VDP-{raw[:4]}-{raw[4:8]}-{raw[8:12]}" if len(raw) == 12 else ""
    sub = db.scalar(select(Subscription).where(Subscription.access_code == code))
    if not sub:
        raise FriendlyError("invalid_code", "Código de acceso no válido.", 404)
    if not sub.is_active():
        raise FriendlyError("subscription_inactive", "La suscripción de ese código no está activa.", 402)
    if user.subscription_id != sub.id:
        devices = db.scalar(select(func.count()).select_from(User).where(User.subscription_id == sub.id)) or 0
        if devices >= MAX_DEVICES:
            raise FriendlyError("too_many_devices",
                                f"Este código ya se usa en {MAX_DEVICES} navegadores. Escríbenos para liberarlo.", 409)
        user.subscription_id = sub.id
        db.commit()
    return status_for(db, user)


# ------------------------------------------------------------------ webhook
HANDLED = {"checkout.session.completed", "customer.subscription.created", "customer.subscription.updated",
           "customer.subscription.deleted", "invoice.payment_failed", "invoice.paid"}


def handle_webhook(db: Session, payload: bytes, signature: str | None) -> dict:
    s = get_settings()
    if not s.stripe_webhook_secret:
        raise FriendlyError("billing_disabled", "Webhook no configurado.", 503)
    try:
        stripe.Webhook.construct_event(payload, signature, s.stripe_webhook_secret)  # verifica la firma
    except (ValueError, stripe.SignatureVerificationError):
        raise FriendlyError("bad_signature", "Firma inválida.", 400)
    import json
    event = json.loads(payload)  # ya verificado: se trabaja con el JSON simple
    etype = event["type"]
    obj = event["data"]["object"]
    if etype not in HANDLED:
        return {"received": True, "ignored": etype}
    try:
        if etype == "checkout.session.completed":
            sub_ref = obj.get("subscription")
            user_id = obj.get("client_reference_id") or (obj.get("metadata") or {}).get("user_id")
            email = (obj.get("customer_details") or {}).get("email")
            if sub_ref and user_id:
                sub_obj = sub_ref if not isinstance(sub_ref, str) else _plain(_client().Subscription.retrieve(sub_ref))
                _apply_subscription_object(db, sub_obj, user_id=user_id, email=email)
        elif etype.startswith("customer.subscription."):
            _apply_subscription_object(db, obj)
        elif etype in ("invoice.payment_failed", "invoice.paid"):
            sid = obj.get("subscription") or ((obj.get("parent") or {}).get("subscription_details") or {}).get(
                "subscription")
            if sid:
                sub = db.scalar(select(Subscription).where(Subscription.stripe_subscription_id == sid))
                if sub and etype == "invoice.payment_failed":
                    sub.status, sub.updated_at = "past_due", utcnow()
        db.commit()
    except Exception as e:
        db.rollback()
        log_error("billing", f"Error procesando webhook {etype}", exc=e)
        raise
    logger.info("Webhook de Stripe procesado: %s", etype)
    return {"received": True, "type": etype}
