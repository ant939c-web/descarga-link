"""Reglas compartidas: validación + detección del enlace, plan del usuario, cuotas y deduplicación."""
from __future__ import annotations

import datetime as dt
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..core.db import Job, User, utcnow
from ..core.urlguard import DnsError, UrlValidationError, assert_resolves_public, egress_guard, normalize_url
from ..platforms.base import PlatformAdapter
from ..platforms.registry import UnsupportedPlatform, adapter_state, detect
from .errors import FriendlyError
from .settings_service import runtime_settings


MAX_REDIRECTS = 5


def expand_short_link(url: str, adapter: PlatformAdapter) -> str:
    """Sigue redirecciones de un enlace corto salto a salto, validando cada destino (SSRF) y exigiendo
    que el destino final pertenezca a la misma plataforma."""
    import http.client
    import urllib.error
    import urllib.request
    from urllib.parse import urljoin

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None

    opener = urllib.request.build_opener(NoRedirect)
    current = url
    for _ in range(MAX_REDIRECTS):
        host = urlsplit(current).hostname or ""
        if not adapter.is_short_link(host):
            break
        req = urllib.request.Request(current, method="GET", headers={"User-Agent": "Mozilla/5.0"})
        try:
            with egress_guard():
                resp = opener.open(req, timeout=10)
            status, location = resp.status, resp.headers.get("Location")
            resp.close()
        except urllib.error.HTTPError as e:
            status, location = e.code, e.headers.get("Location")
        except (OSError, http.client.HTTPException):
            raise FriendlyError("network", "No se pudo abrir el enlace corto.", 502)
        if status not in (301, 302, 303, 307, 308) or not location:
            raise FriendlyError("unavailable", "El enlace corto no redirige a ningún contenido.", 422)
        try:
            current = normalize_url(urljoin(current, location))
        except UrlValidationError as e:
            raise FriendlyError("invalid_url", str(e), 400)
        target_host = urlsplit(current).hostname or ""
        if not adapter.matches_host(target_host):
            raise FriendlyError("invalid_url", "El enlace corto redirige fuera de la plataforma.", 400)
    return current


def resolve_link(raw: str) -> tuple[str, PlatformAdapter, dict]:
    try:
        url = normalize_url(raw)
    except UrlValidationError as e:
        raise FriendlyError("invalid_url", str(e), 400)
    try:
        adapter = detect(url)
    except UnsupportedPlatform as e:
        raise FriendlyError("unsupported_platform", str(e), 422)
    state = adapter_state(adapter, runtime_settings.get("adapters"))
    if not state["enabled"]:
        raise FriendlyError("platform_disabled", f"{adapter.name} está deshabilitado temporalmente.", 422)
    if adapter.key != "testsource":
        try:
            assert_resolves_public(urlsplit(url).hostname)
        except DnsError as e:
            raise FriendlyError("dns_failed", str(e), 422)
        except UrlValidationError as e:
            raise FriendlyError("blocked_network", str(e), 400)
        if adapter.is_short_link(urlsplit(url).hostname or ""):
            url = expand_short_link(url, adapter)
    ctype = adapter.classify(url)
    return url, adapter, {"key": ctype.key, "label": ctype.label}


def effective_plan(user: User) -> str:
    return getattr(user, "effective_plan", None) or user.plan


def user_plan(user: User) -> dict:
    plans = runtime_settings.get("plans")
    name = effective_plan(user)
    return {"name": name, **plans.get(name, plans["free"])}


def option_restriction(option, user: User) -> str | None:
    plan = user_plan(user)
    limits = runtime_settings.get("limits")
    max_mb = min(plan["max_filesize_mb"], limits["max_filesize_mb"])
    if option.height and option.width and min(option.height, option.width) > plan["max_height"]:
        return "premium"
    if option.size_bytes and option.size_bytes > max_mb * 1024 * 1024:
        return "too_large"
    return None


def downloads_today(db: Session, user_id: str) -> int:
    start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    return db.scalar(select(func.count()).select_from(Job).where(Job.user_id == user_id,
                                                                   Job.created_at >= start)) or 0


def check_quotas(db: Session, user: User, queue_size: int, storage_bytes: int) -> None:
    limits = runtime_settings.get("limits")
    plan = user_plan(user)
    if downloads_today(db, user.id) >= plan["daily_downloads"]:
        raise FriendlyError("quota", f"Alcanzaste el límite diario de {plan['daily_downloads']} descargas "
                                     f"de tu plan.", 429)
    active = db.scalar(select(func.count()).select_from(Job).where(
        Job.user_id == user.id, Job.status.in_(("queued", "running", "processing")))) or 0
    if active >= limits["max_active_jobs_per_user"]:
        raise FriendlyError("too_many_active", "Tienes demasiadas descargas en curso. Espera a que terminen.", 429)
    if queue_size >= limits["max_queue_size"]:
        raise FriendlyError("busy", "El servidor está ocupado. Intenta de nuevo en unos minutos.", 503)
    if storage_bytes >= limits["storage_quota_mb"] * 1024 * 1024:
        raise FriendlyError("storage_full", "El almacenamiento temporal está lleno. Intenta más tarde.", 503)


def find_reusable(db: Session, user_id: str, key: str, ttl_minutes: int) -> tuple[Job | None, Job | None]:
    """Devuelve (trabajo activo/completado del mismo usuario, archivo completado reutilizable de cualquiera)."""
    cutoff = utcnow() - dt.timedelta(minutes=ttl_minutes - 5)
    mine = db.scalar(select(Job).where(Job.user_id == user_id, Job.canonical_key == key, Job.hidden.is_(False),
                                       Job.status.in_(("queued", "running", "processing", "completed")))
                     .order_by(Job.created_at.desc()))
    if mine and mine.status == "completed" and (mine.finished_at or utcnow()) < cutoff:
        mine = None
    shared = db.scalar(select(Job).where(Job.canonical_key == key, Job.status == "completed",
                                         Job.finished_at >= cutoff).order_by(Job.finished_at.desc()))
    return mine, shared
