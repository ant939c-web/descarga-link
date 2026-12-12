"""API del panel administrativo (sesión por cookie firmada + cabecera anti-CSRF)."""
from __future__ import annotations

import asyncio
import datetime as dt
import shutil

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response
from sqlalchemy import case, delete, func, or_, select
from sqlalchemy.orm import Session

from ..core.config import get_settings
from ..core.db import AdGate, AnalyzeLog, ErrorLog, IpBlock, Job, Subscription, User, get_db, utcnow
from ..core.security import (ADMIN_COOKIE, ADMIN_SESSION_SECONDS, admin_token, block_ip, check_admin_password,
                             enforce_rate, require_admin, unblock_ip)
from ..core.urlguard import egress_guard
from ..platforms.registry import adapter_state, all_adapters, get_adapter
from ..services import metadata
from ..services.access import resolve_link
from ..services.downloader import DownloadRequest, LiveProgress, run_download
from ..services.errors import FriendlyError, log_error
from ..services.jobs import cleanup_expired, manager, storage_usage_bytes
from ..services.billing import enabled as billing_enabled
from ..services.settings_service import runtime_settings
from .schemas import AdapterPatch, AdminLoginIn, BlockIn, UserPatch, VerifyIn

router = APIRouter(prefix="/api/admin")
guard = [Depends(require_admin)]


def _iso(d):
    return d.isoformat() + "Z" if d else None


@router.post("/login")
def login(body: AdminLoginIn, request: Request, response: Response):
    enforce_rate(request, "admin_login", 5)
    if not get_settings().admin_password:
        raise HTTPException(503, detail={"code": "admin_disabled",
                                         "message": "Panel deshabilitado: define VDP_ADMIN_PASSWORD."})
    if not check_admin_password(body.password):
        raise HTTPException(401, detail={"code": "bad_credentials", "message": "Contraseña incorrecta."})
    response.set_cookie(ADMIN_COOKIE, admin_token(), max_age=ADMIN_SESSION_SECONDS, httponly=True,
                        samesite="strict", secure=get_settings().cookie_secure, path="/api/admin")
    return {"ok": True}


@router.post("/logout")
def logout(response: Response):
    response.delete_cookie(ADMIN_COOKIE, path="/api/admin")
    return {"ok": True}


@router.get("/me", dependencies=guard)
def me():
    return {"ok": True}


# ---------------------------------------------------------------- estadísticas
@router.get("/stats", dependencies=guard)
def stats(days: int = Query(14, ge=1, le=90), db: Session = Depends(get_db)):
    since = utcnow() - dt.timedelta(days=days)
    by_status = dict(db.execute(select(Job.status, func.count()).group_by(Job.status)).all())
    platform_rows = db.execute(
        select(Job.platform, func.count(), func.sum(case((Job.status == "completed", 1), else_=0)))
        .where(Job.created_at >= since).group_by(Job.platform).order_by(func.count().desc())).all()
    analyze_rows = db.execute(
        select(AnalyzeLog.platform, func.count(), func.sum(case((AnalyzeLog.ok, 1), else_=0)))
        .where(AnalyzeLog.created_at >= since).group_by(AnalyzeLog.platform)).all()
    day = func.date(Job.created_at)
    series = db.execute(select(day, func.count()).where(Job.created_at >= since).group_by(day).order_by(day)).all()
    bytes_served = db.scalar(select(func.coalesce(func.sum(Job.file_size), 0)).where(
        Job.status.in_(("completed", "expired")), Job.created_at >= since))
    return {
        "users_total": db.scalar(select(func.count()).select_from(User)),
        "users_active": db.scalar(select(func.count()).select_from(User).where(User.last_seen_at >= since)),
        "users_premium": db.scalar(select(func.count()).select_from(User).where(User.plan == "premium")),
        "jobs_by_status": by_status,
        "jobs_total": sum(by_status.values()),
        "platforms": [{"platform": p, "downloads": n, "completed": int(c or 0)} for p, n, c in platform_rows],
        "analyses": [{"platform": p, "total": n, "ok": int(c or 0)} for p, n, c in analyze_rows],
        "daily": [{"date": str(d), "downloads": n} for d, n in series],
        "bytes_processed": int(bytes_served or 0),
        "errors_24h": db.scalar(select(func.count()).select_from(ErrorLog).where(
            ErrorLog.created_at >= utcnow() - dt.timedelta(hours=24))),
        "queue": {"queued": manager.queue_size(), "running": manager.running_count()},
        "storage": _storage(),
        "monetization": _monetization_stats(db, since),
    }


def _monetization_stats(db: Session, since) -> dict:
    s = get_settings()
    subs = db.scalars(select(Subscription)).all()
    active = [x for x in subs if x.is_active()]
    gates_done = db.scalar(select(func.count()).select_from(AdGate).where(
        AdGate.consumed.is_(True), AdGate.created_at >= since)) or 0
    gates_total = db.scalar(select(func.count()).select_from(AdGate).where(AdGate.created_at >= since)) or 0
    return {"subscriptions_active": len(active), "subscriptions_total": len(subs),
            "mrr_cents": len(active) * s.premium_price_cents, "currency": s.premium_currency,
            "ad_gates_completed": gates_done, "ad_gates_started": gates_total,
            "ad_views": gates_done * runtime_settings.get("monetization")["ads_per_download"],
            "billing_enabled": billing_enabled()}


@router.get("/subscriptions", dependencies=guard)
def subscriptions(page: int = Query(1, ge=1), size: int = Query(50, le=200), db: Session = Depends(get_db)):
    devices = select(func.count(User.id)).where(User.subscription_id == Subscription.id).scalar_subquery()
    rows = db.execute(select(Subscription, devices).order_by(Subscription.created_at.desc())
                      .offset((page - 1) * size).limit(size + 1)).all()
    return {"items": [{"id": x.id, "provider": x.provider or "stripe",
                       "provider_subscription_id": x.provider_subscription_id or x.stripe_subscription_id,
                       "email": x.email, "status": x.status, "active": x.is_active(),
                       "current_period_end": _iso(x.current_period_end), "cancel_at_period_end": x.cancel_at_period_end,
                       "stripe_customer_id": x.stripe_customer_id, "stripe_subscription_id": x.stripe_subscription_id,
                       "owner_user_id": x.owner_user_id, "devices": n, "created_at": _iso(x.created_at)}
                      for x, n in rows[:size]], "has_more": len(rows) > size}


def _storage() -> dict:
    s = get_settings()
    used = storage_usage_bytes()
    disk = shutil.disk_usage(s.downloads_dir if s.downloads_dir.exists() else s.data_dir)
    return {"used_bytes": used, "quota_bytes": runtime_settings.get("limits")["storage_quota_mb"] * 1024 * 1024,
            "disk_free_bytes": disk.free, "disk_total_bytes": disk.total}


@router.get("/storage", dependencies=guard)
def storage():
    return _storage()


@router.post("/cleanup", dependencies=guard)
async def cleanup():
    return await asyncio.to_thread(cleanup_expired)


# ---------------------------------------------------------------- usuarios
@router.get("/users", dependencies=guard)
def users(q: str | None = Query(None, max_length=64), page: int = Query(1, ge=1), size: int = Query(25, le=100),
          db: Session = Depends(get_db)):
    count = select(func.count(Job.id)).where(Job.user_id == User.id).scalar_subquery()
    stmt = select(User, count)
    if q:
        stmt = stmt.where(or_(User.id.contains(q), User.last_ip.contains(q), User.note.contains(q)))
    rows = db.execute(stmt.order_by(User.last_seen_at.desc()).offset((page - 1) * size).limit(size + 1)).all()
    return {"items": [{"id": u.id, "plan": u.plan, "blocked": u.blocked, "note": u.note, "last_ip": u.last_ip,
                       "created_at": _iso(u.created_at), "last_seen_at": _iso(u.last_seen_at), "downloads": n}
                      for u, n in rows[:size]], "has_more": len(rows) > size}


@router.patch("/users/{user_id}", dependencies=guard)
def patch_user(user_id: str, body: UserPatch, db: Session = Depends(get_db)):
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(404)
    for field in ("plan", "blocked", "note"):
        if (v := getattr(body, field)) is not None:
            setattr(user, field, v)
    return {"ok": True}


# ---------------------------------------------------------------- descargas
@router.get("/downloads", dependencies=guard)
def downloads(status: str | None = None, platform: str | None = None, page: int = Query(1, ge=1),
              size: int = Query(25, le=100), db: Session = Depends(get_db)):
    stmt = select(Job)
    if status:
        stmt = stmt.where(Job.status == status)
    if platform:
        stmt = stmt.where(Job.platform == platform)
    rows = db.scalars(stmt.order_by(Job.created_at.desc()).offset((page - 1) * size).limit(size + 1)).all()
    return {"items": [{"id": j.id, "user_id": j.user_id, "platform": j.platform, "url": j.url, "title": j.title,
                       "option": j.option_label, "status": j.status, "error": j.error, "file_size": j.file_size,
                       "ip": j.client_ip, "created_at": _iso(j.created_at), "finished_at": _iso(j.finished_at)}
                      for j in rows[:size]], "has_more": len(rows) > size}


@router.post("/downloads/{job_id}/cancel", dependencies=guard)
def admin_cancel(job_id: str):
    return {"ok": manager.cancel(job_id)}


# ---------------------------------------------------------------- errores
@router.get("/errors", dependencies=guard)
def errors(page: int = Query(1, ge=1), size: int = Query(50, le=200), source: str | None = None,
           db: Session = Depends(get_db)):
    stmt = select(ErrorLog)
    if source:
        stmt = stmt.where(ErrorLog.source == source)
    rows = db.scalars(stmt.order_by(ErrorLog.id.desc()).offset((page - 1) * size).limit(size + 1)).all()
    return {"items": [{"id": e.id, "created_at": _iso(e.created_at), "source": e.source, "platform": e.platform,
                       "message": e.message, "detail": e.detail, "url": e.url, "user_id": e.user_id, "ip": e.ip}
                      for e in rows[:size]], "has_more": len(rows) > size}


@router.delete("/errors", dependencies=guard)
def clear_errors(db: Session = Depends(get_db)):
    db.execute(delete(ErrorLog))
    return {"ok": True}


# ---------------------------------------------------------------- configuración
SECTIONS = ("limits", "plans", "ads", "abuse", "monetization")


@router.get("/settings", dependencies=guard)
def get_all_settings():
    data = runtime_settings.all()
    return {k: data[k] for k in SECTIONS}


@router.put("/settings/{section}", dependencies=guard)
def put_settings(section: str, value: dict = Body(...)):
    if section not in SECTIONS:
        raise HTTPException(404)
    _validate_section(section, value)
    return runtime_settings.update(section, value)


def _validate_section(section: str, value: dict):
    current = runtime_settings.get(section)

    def check(cur, new, path):
        if not isinstance(new, dict):
            raise HTTPException(422, detail={"code": "invalid", "message": f"{path}: se esperaba un objeto"})
        for k, v in new.items():
            if k not in cur:
                raise HTTPException(422, detail={"code": "invalid", "message": f"Clave desconocida: {path}.{k}"})
            if isinstance(cur[k], dict):
                check(cur[k], v, f"{path}.{k}")
            elif isinstance(cur[k], bool):
                if not isinstance(v, bool):
                    raise HTTPException(422, detail={"code": "invalid", "message": f"{path}.{k} debe ser booleano"})
            elif isinstance(cur[k], int):
                if isinstance(v, bool) or not isinstance(v, int) or v < 0 or v > 10 ** 9:
                    raise HTTPException(422, detail={"code": "invalid",
                                                     "message": f"{path}.{k} debe ser un entero ≥ 0"})
            elif isinstance(cur[k], str):
                if not isinstance(v, str) or len(v) > 20000:
                    raise HTTPException(422, detail={"code": "invalid", "message": f"{path}.{k} texto inválido"})

    check(current, value, section)
    if section == "limits" and value.get("max_concurrent_jobs") == 0:
        raise HTTPException(422, detail={"code": "invalid", "message": "La concurrencia mínima es 1."})


# ---------------------------------------------------------------- adaptadores
@router.get("/adapters", dependencies=guard)
def adapters():
    cfg = runtime_settings.get("adapters")
    return {"items": [{**a.public_info(), "extractors": list(a.extractors), **adapter_state(a, cfg),
                       "last_verification": cfg.get(a.key, {}).get("last_verification")}
                      for a in all_adapters()]}


@router.patch("/adapters/{key}", dependencies=guard)
def patch_adapter(key: str, body: AdapterPatch):
    if not get_adapter(key):
        raise HTTPException(404)
    if body.enabled is not None:
        runtime_settings.update("adapters", {key: {"enabled": body.enabled}})
    return {"ok": True}


@router.post("/adapters/{key}/verify", dependencies=guard)
async def verify_adapter(key: str, body: VerifyIn):
    """Prueba real: analiza un enlace público y descarga la opción más pequeña. Solo si todo funciona,
    la plataforma se marca como verificada."""
    adapter = get_adapter(key)
    if not adapter:
        raise HTTPException(404)
    report = await run_verification(adapter.key, body.url)
    return report


async def run_verification(key: str, url: str) -> dict:
    adapter = get_adapter(key)
    report = {"platform": key, "url": url, "at": _iso(utcnow()), "steps": [], "verified": False}
    try:
        norm, detected, ctype = await asyncio.to_thread(resolve_link, url)
        if detected.key != key:
            raise FriendlyError("mismatch", f"El enlace corresponde a {detected.name}, no a {adapter.name}.")
        result = await metadata.analyze(norm, detected, ctype, use_cache=False)
        report["steps"].append({"step": "analyze", "ok": True, "title": result.title,
                                "options": [o.id for o in result.options]})
        video_opts = [o for o in result.options if o.kind == "video"]
        target = min(video_opts, key=lambda o: o.size_bytes or 10 ** 12) if video_opts else result.options[0]
        s = get_settings()
        workdir = s.downloads_dir / f"verify-{key}"
        shutil.rmtree(workdir, ignore_errors=True)
        req = DownloadRequest(job_id="verify", url=result.webpage_url, adapter=detected,
                              format_spec=target.format_spec, kind=target.kind, ext=target.ext,
                              strip_audio=target.strip_audio, extract_mp3=target.extract_mp3,
                              requires_merge=target.requires_merge, estimated_bytes=target.size_bytes,
                              max_filesize=500 * 1024 * 1024, timeout=600, workdir=workdir,
                              allow_private=s.enable_test_adapter and key == "testsource")
        import threading
        path = await asyncio.to_thread(run_download, req, LiveProgress(), threading.Event())
        report["steps"].append({"step": "download", "ok": True, "option": target.id, "bytes": path.stat().st_size})
        shutil.rmtree(workdir, ignore_errors=True)
        report["verified"] = True
    except FriendlyError as e:
        report["steps"].append({"step": "error", "ok": False, "code": e.code, "message": e.message})
        log_error("verify", f"{e.code}: {e.message}", platform=key, url=url, detail=str(e.__cause__ or ""))
    except Exception as e:
        report["steps"].append({"step": "error", "ok": False, "message": str(e)[:500]})
        log_error("verify", "Error inesperado en verificación", platform=key, url=url, exc=e)
    update = {"last_verification": report}
    if report["verified"]:
        update.update({"verified": True, "verified_at": report["at"]})
    else:
        update["verified"] = False
    runtime_settings.update("adapters", {key: update})
    return report


# ---------------------------------------------------------------- bloqueos
@router.get("/blocks", dependencies=guard)
def blocks(db: Session = Depends(get_db)):
    rows = db.scalars(select(IpBlock).order_by(IpBlock.created_at.desc())).all()
    return {"items": [{"ip": b.ip, "reason": b.reason, "created_at": _iso(b.created_at),
                       "expires_at": _iso(b.expires_at),
                       "active": b.expires_at is None or b.expires_at > utcnow()} for b in rows]}


@router.post("/blocks", dependencies=guard)
def add_block(body: BlockIn):
    block_ip(body.ip.strip(), body.reason or "Bloqueo manual", body.minutes)
    return {"ok": True}


@router.delete("/blocks/{ip:path}", dependencies=guard)
def remove_block(ip: str):
    unblock_ip(ip)
    return {"ok": True}
