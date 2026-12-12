"""Anuncios obligatorios por descarga para el plan gratuito.

El servidor registra cuándo empieza cada anuncio y solo lo da por visto si pasó el tiempo mínimo
(medido en el servidor, no en el navegador). La descarga exige una "puerta" completa, ligada al mismo
usuario, al mismo análisis y a la misma opción, y de un solo uso.
"""
from __future__ import annotations

import datetime as dt
import time

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.db import AdGate, User, utcnow
from .errors import FriendlyError
from .settings_service import runtime_settings

GATE_TTL_MINUTES = 30
TOLERANCE_SECONDS = 0.5


def config() -> dict:
    return runtime_settings.get("monetization")


def required_for(user: User) -> int:
    cfg = config()
    if not cfg["ad_gate_enabled"] or getattr(user, "effective_plan", user.plan) == "premium":
        return 0
    return max(0, int(cfg["ads_per_download"]))


def _public(gate: AdGate) -> dict:
    done = sum(1 for v in gate.views if v.get("completed"))
    return {"gate_id": gate.id, "required": gate.required, "seconds": gate.seconds, "completed": done,
            "ready": done >= gate.required,
            "ads": [{"index": i, "url": f"/api/ad/download_{i + 1}"} for i in range(gate.required)]}


def create(db: Session, user: User, token: str, option_id: str) -> dict:
    n = required_for(user)
    if n == 0:
        return {"gate_id": None, "required": 0, "ready": True}
    # Reutiliza una puerta pendiente para la misma descarga (p. ej. si recargó la página)
    cutoff = utcnow() - dt.timedelta(minutes=GATE_TTL_MINUTES)
    gate = db.scalar(select(AdGate).where(AdGate.user_id == user.id, AdGate.token == token,
                                          AdGate.option_id == option_id, AdGate.consumed.is_(False),
                                          AdGate.created_at >= cutoff).order_by(AdGate.created_at.desc()))
    if gate is None:
        gate = AdGate(user_id=user.id, token=token, option_id=option_id, required=n,
                      seconds=int(config()["ad_seconds"]), views=[{} for _ in range(n)])
        db.add(gate)
        db.commit()
    return _public(gate)


def _own(db: Session, user: User, gate_id: str) -> AdGate:
    gate = db.get(AdGate, gate_id)
    if not gate or gate.user_id != user.id or gate.consumed:
        raise FriendlyError("gate_not_found", "La sesión de anuncios no existe o ya se usó.", 404)
    if gate.created_at < utcnow() - dt.timedelta(minutes=GATE_TTL_MINUTES):
        raise FriendlyError("gate_expired", "La sesión de anuncios expiró. Vuelve a intentarlo.", 410)
    return gate


def start(db: Session, user: User, gate_id: str, index: int) -> dict:
    gate = _own(db, user, gate_id)
    if not 0 <= index < gate.required:
        raise FriendlyError("bad_index", "Anuncio inválido.", 400)
    if index > 0 and not gate.views[index - 1].get("completed"):
        raise FriendlyError("out_of_order", "Primero termina el anuncio anterior.", 409)
    views = [dict(v) for v in gate.views]
    if not views[index].get("started"):
        views[index]["started"] = time.time()
        gate.views = views
        db.commit()
    return _public(gate) | {"index": index, "remaining": _remaining(gate, index)}


def _remaining(gate: AdGate, index: int) -> float:
    started = gate.views[index].get("started")
    if not started:
        return float(gate.seconds)
    return max(0.0, gate.seconds - (time.time() - started))


def complete(db: Session, user: User, gate_id: str, index: int) -> dict:
    gate = _own(db, user, gate_id)
    if not 0 <= index < gate.required or not gate.views[index].get("started"):
        raise FriendlyError("not_started", "Ese anuncio no se ha iniciado.", 409)
    remaining = _remaining(gate, index)
    if remaining > TOLERANCE_SECONDS:
        raise FriendlyError("too_early", f"Faltan {int(remaining + 0.99)} s para terminar el anuncio.", 425)
    views = [dict(v) for v in gate.views]
    views[index]["completed"] = time.time()
    gate.views = views
    db.commit()
    return _public(gate)


def consume(db: Session, user: User, gate_id: str | None, token: str, option_id: str) -> None:
    """Valida y marca como usada la puerta antes de crear la descarga."""
    if required_for(user) == 0:
        return
    if not gate_id:
        raise FriendlyError("ads_required", "Mira los anuncios para descargar o hazte Premium (sin anuncios).", 402)
    gate = _own(db, user, gate_id)
    if gate.token != token or gate.option_id != option_id:
        raise FriendlyError("gate_mismatch", "Los anuncios vistos corresponden a otra descarga.", 409)
    if sum(1 for v in gate.views if v.get("completed")) < gate.required:
        raise FriendlyError("ads_required", "Aún faltan anuncios por ver.", 402)
    gate.consumed = True
