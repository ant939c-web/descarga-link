"""API pública: análisis, descargas, historial, plataformas y configuración del cliente."""
from __future__ import annotations

import asyncio
import re
import urllib.request
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.config import get_settings
from ..core.db import AnalyzeLog, Job, User, get_db, session_scope
from ..core.security import current_user, client_ip, enforce_rate
from ..core.urlguard import egress_guard, is_public_ip, normalize_url, UrlValidationError
from ..platforms.registry import adapter_state, all_adapters, get_adapter
from ..services import adgate, billing, metadata
from ..services.access import (check_quotas, downloads_today, find_reusable, option_restriction, resolve_link,
                               user_plan)
from ..services.errors import FriendlyError, log_error
from ..services.fileproc import MIME
from ..services.jobs import ACTIVE, job_key, manager, storage_usage_bytes
from ..services.settings_service import runtime_settings
from .schemas import AnalyzeIn, BatchAnalyzeIn, CheckoutIn, DownloadIn, GateIn, LicenseIn, RestoreIn

router = APIRouter(prefix="/api")


def _limits():
    return runtime_settings.get("limits")


# ---------------------------------------------------------------- info general
@router.get("/health")
def health():
    from ..services.fileproc import ffmpeg_available
    return {"status": "ok", "ffmpeg": ffmpeg_available(), "queue": manager.queue_size(),
            "running": manager.running_count()}


@router.get("/platforms")
def platforms():
    cfg = runtime_settings.get("adapters")
    out = []
    for a in all_adapters():
        st = adapter_state(a, cfg)
        if st["enabled"] and a.key != "testsource":
            out.append({**a.public_info(), "verified": st["verified"]})
    return {"platforms": out}


@router.get("/me")
def me(user: User = Depends(current_user), db: Session = Depends(get_db)):
    plan = user_plan(user)
    ads = runtime_settings.get("ads")
    show_ads = ads["enabled"] and plan.get("ads", True)
    return {
        "plan": plan,
        "downloads_today": downloads_today(db, user.id),
        "limits": {k: _limits()[k] for k in ("max_filesize_mb", "max_duration_seconds", "file_ttl_minutes")},
        "ads": [slot for slot, cfg in ads["slots"].items()
                if show_ads and cfg.get("enabled") and cfg.get("html") and not slot.startswith("download_")],
        "ads_per_download": adgate.required_for(user),
        "ad_seconds": adgate.config()["ad_seconds"],
        "billing": billing.public_config(),
        "desktop": get_settings().desktop,
        "app_version": get_settings().app_version,
    }


@router.get("/ad/{slot}", include_in_schema=False)
def ad_slot(slot: str):
    """Documento aislado con el código del anuncio. Se inserta en un <iframe sandbox> sin allow-same-origin,
    así el anuncio no puede leer cookies ni modificar la página ni bloquear las descargas."""
    cfg = runtime_settings.get("ads")["slots"].get(slot)
    is_download_slot = slot in ("download_1", "download_2")
    configured = runtime_settings.get("ads")["enabled"] and cfg and cfg.get("enabled") and cfg.get("html")
    if is_download_slot and not configured:
        return Response(_house_ad(slot), media_type="text/html", headers={
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; "
                                       "frame-ancestors 'self'",
            "X-Frame-Options": "SAMEORIGIN", "Cache-Control": "no-cache"})
    if not configured:
        raise HTTPException(404)
    html = f"<!doctype html><html><head><meta charset=utf-8><style>html,body{{margin:0;background:transparent;" \
           f"display:flex;justify-content:center;align-items:center;min-height:100%}}</style></head>" \
           f"<body>{cfg.get('html', '')}</body></html>"
    return Response(html, media_type="text/html", headers={
        "Content-Security-Policy": "default-src https: data: 'unsafe-inline' 'unsafe-eval'; frame-ancestors 'self'",
        "X-Frame-Options": "SAMEORIGIN", "Cache-Control": "no-cache"})


def _house_ad(slot: str) -> str:
    """Anuncio propio (promoción de Premium) cuando no hay anuncios externos configurados."""
    price = billing.public_config()
    amount = f"{price['price_cents'] / 100:.2f}".replace(".00", "")
    variant = slot.endswith("2")
    title = "Descarga sin esperas" if variant else "Sin anuncios por solo $" + amount + " al mes"
    body = ("Con Premium tus descargas empiezan al instante, con prioridad en la cola y hasta 8K."
            if variant else "Hazte Premium y olvídate de los anuncios antes de cada descarga.")
    cta = (f"<a>Menú Premium · ${amount}/mes</a>" if get_settings().desktop
           else f'<a href="/#/premium" target="_blank" rel="noopener">Ver Premium · ${amount}/mes</a>')
    return f"""<!doctype html><html lang=es><head><meta charset=utf-8><style>
html,body{{margin:0;height:100%;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif}}
body{{display:grid;place-items:center;background:linear-gradient(135deg,#1e3a8a,#4c1d95);color:#fff;text-align:center}}
.b{{padding:24px}}h1{{margin:0 0 10px;font-size:clamp(20px,5vw,30px);letter-spacing:-.02em}}
p{{margin:0 auto 18px;max-width:420px;opacity:.9;line-height:1.5}}
a{{display:inline-block;background:#fff;color:#3730a3;font-weight:700;padding:12px 22px;border-radius:12px;
text-decoration:none}}small{{display:block;margin-top:14px;opacity:.6;font-size:11px;letter-spacing:.1em}}
</style></head><body><div class=b><h1>{title}</h1><p>{body}</p>
{cta}
<small>ANUNCIO DE VIDEO DOWNLOADER PRO</small></div></body></html>"""


# ---------------------------------------------------------------- análisis
def _serialize(result: metadata.AnalysisResult, user: User) -> dict:
    adapter = get_adapter(result.platform)
    opts = []
    for o in result.options:
        d = o.public()
        d["restricted"] = option_restriction(o, user)
        opts.append(d)
    max_dur = _limits()["max_duration_seconds"]
    return {
        "token": result.token, "platform": adapter.public_info() if adapter else {"key": result.platform},
        "content_type": result.content_type, "url": result.url, "title": result.title,
        "uploader": result.uploader, "duration": result.duration,
        "thumbnail": f"/api/thumbnail/{result.token}" if result.thumbnail else None,
        "width": result.width, "height": result.height,
        "too_long": bool(result.duration and result.duration > max_dur),
        "options": opts,
    }


async def _analyze_one(raw_url: str, user: User, ip: str) -> dict:
    url, adapter, ctype = await asyncio.to_thread(resolve_link, raw_url)
    try:
        result = await metadata.analyze(url, adapter, ctype)
    except FriendlyError as e:
        _log_analyze(adapter.key, False, user.id)
        if e.code not in ("private", "login_required", "unavailable", "unsupported", "no_video", "live", "restricted"):
            log_error("analyze", f"{e.code}: {e.message}", detail=str(e.__cause__ or "")[:4000],
                      platform=adapter.key, url=url, user_id=user.id, ip=ip)
        raise
    except Exception as e:
        _log_analyze(adapter.key, False, user.id)
        log_error("analyze", "Error inesperado al analizar", platform=adapter.key, url=url, user_id=user.id, ip=ip,
                  exc=e)
        raise FriendlyError("extract_failed", "No se pudo analizar el enlace. Intenta de nuevo.", 502)
    _log_analyze(adapter.key, True, user.id)
    return _serialize(result, user)


def _log_analyze(platform: str, ok: bool, user_id: str):
    with session_scope() as db:
        db.add(AnalyzeLog(platform=platform, ok=ok, user_id=user_id))


@router.post("/analyze")
async def analyze(body: AnalyzeIn, request: Request, user: User = Depends(current_user)):
    enforce_rate(request, "analyze", _limits()["analyze_per_minute"])
    return await _analyze_one(body.url, user, client_ip(request))


@router.post("/analyze/batch")
async def analyze_batch(body: BatchAnalyzeIn, request: Request, user: User = Depends(current_user)):
    ip = client_ip(request)
    results = []
    sem = asyncio.Semaphore(3)

    async def one(u: str):
        enforce_rate(request, "analyze", _limits()["analyze_per_minute"])
        async with sem:
            try:
                return {"input": u, "ok": True, "result": await _analyze_one(u, user, ip)}
            except FriendlyError as e:
                return {"input": u, "ok": False, "error": {"code": e.code, "message": e.message}}

    for u in body.urls:  # el rate-limit se aplica por enlace
        try:
            results.append(asyncio.create_task(one(u)))
        except HTTPException:
            break
    out = []
    for t in results:
        try:
            out.append(await t)
        except HTTPException as e:
            out.append({"ok": False, "error": e.detail})
    return {"items": out}


@router.get("/thumbnail/{token}")
async def thumbnail(token: str):
    if not re.fullmatch(r"[a-f0-9]{32}", token):
        raise HTTPException(404)
    src = metadata.cache.find_thumb(token)
    if not src:
        raise HTTPException(404)
    try:
        src = normalize_url(src)
    except UrlValidationError:
        raise HTTPException(404)
    allow_private = get_settings().enable_test_adapter

    def fetch():
        with egress_guard(allow_private=allow_private):
            req = urllib.request.Request(src, headers={"User-Agent": "Mozilla/5.0", "Accept": "image/*"})
            with urllib.request.urlopen(req, timeout=10) as r:
                ctype = r.headers.get("Content-Type", "").split(";")[0].strip().lower()
                if ctype not in ("image/jpeg", "image/png", "image/webp", "image/gif", "image/avif"):
                    raise ValueError("tipo no permitido")
                data = r.read(5 * 1024 * 1024 + 1)
                if len(data) > 5 * 1024 * 1024:
                    raise ValueError("demasiado grande")
                return data, ctype

    try:
        data, ctype = await asyncio.to_thread(fetch)
    except Exception:
        raise HTTPException(404)
    return Response(data, media_type=ctype, headers={"Cache-Control": "private, max-age=3600",
                                                      "X-Content-Type-Options": "nosniff"})


# ---------------------------------------------------------------- descargas
def _job_out(job: Job) -> dict:
    d = {
        "id": job.id, "platform": job.platform, "url": job.url, "title": job.title, "option_id": job.option_id,
        "option_label": job.option_label, "kind": job.kind, "ext": job.ext, "file_name": job.file_name,
        "file_size": job.file_size, "estimated_bytes": job.estimated_bytes, "error": job.error,
        "attempts": job.attempts, "created_at": job.created_at.isoformat() + "Z",
        "finished_at": job.finished_at.isoformat() + "Z" if job.finished_at else None,
        "thumbnail": None,
    }
    d.update(manager.live_view(job))
    d["download_url"] = f"/api/downloads/{job.id}/file" if job.status == "completed" else None
    return d


def _option_label(o) -> str:
    base = {"video": "Video", "video_noaudio": "Video sin audio", "audio": "Audio"}[o.kind]
    return o.label if o.kind == "audio" else f"{base} {o.label}"


@router.post("/downloads", status_code=201)
async def create_download(body: DownloadIn, request: Request, user: User = Depends(current_user),
                          db: Session = Depends(get_db)):
    enforce_rate(request, "download", _limits()["downloads_per_minute"])
    result = metadata.cache.get(body.token)
    if result is None:
        raise HTTPException(410, detail={"code": "analysis_expired",
                                         "message": "El análisis expiró. Analiza el enlace de nuevo."})
    option = result.option(body.option_id)
    if option is None:
        raise HTTPException(404, detail={"code": "option_not_found", "message": "Esa opción no está disponible."})
    restriction = option_restriction(option, user)
    if restriction == "premium":
        raise FriendlyError("premium_required", "Esta resolución está disponible en el plan Premium.", 402)
    if restriction == "too_large":
        raise FriendlyError("too_large", "El archivo supera el tamaño máximo permitido para tu plan.", 413)
    if result.duration and result.duration > _limits()["max_duration_seconds"]:
        raise FriendlyError("too_long", "El video supera la duración máxima permitida.", 413)
    adapter = get_adapter(result.platform)
    if not adapter or not adapter_state(adapter, runtime_settings.get("adapters"))["enabled"]:
        raise FriendlyError("platform_disabled", "La plataforma está deshabilitada temporalmente.", 422)

    key = job_key(result.canonical_url, option.id)
    mine, shared = find_reusable(db, user.id, key, _limits()["file_ttl_minutes"])
    if mine and (mine.status in ACTIVE or (mine.file_path and Path(mine.file_path).exists())):
        return {"job": _job_out(mine), "deduplicated": True}

    check_quotas(db, user, manager.queue_size(), storage_usage_bytes())
    adgate.consume(db, user, body.gate_id, body.token, option.id)
    job = Job(user_id=user.id, platform=result.platform, url=result.webpage_url, canonical_key=key,
              option_id=option.id, option_label=_option_label(option), format_spec=option.format_spec,
              kind=option.kind, ext=option.ext, strip_audio=option.strip_audio, title=result.title,
              thumbnail=result.thumbnail, estimated_bytes=option.size_bytes, client_ip=client_ip(request))
    reused = shared and shared.file_path and Path(shared.file_path).exists()
    if reused:  # archivo idéntico ya procesado: no se descarga otra vez
        from ..core.db import utcnow
        job.status, job.progress, job.file_path = "completed", 100.0, shared.file_path
        job.file_name, job.file_size, job.finished_at = shared.file_name, shared.file_size, utcnow()
        job.downloaded_bytes = shared.file_size or 0
    db.add(job)
    db.commit()
    if not reused:
        priority = 1 if user_plan(user)["name"] == "premium" else 5
        await manager.enqueue(job.id, priority)
    return {"job": _job_out(job), "deduplicated": bool(reused)}


@router.get("/downloads")
def list_downloads(ids: str | None = Query(default=None, max_length=2000), user: User = Depends(current_user),
                   db: Session = Depends(get_db)):
    q = select(Job).where(Job.user_id == user.id, Job.hidden.is_(False))
    if ids:
        id_list = [i for i in ids.split(",") if re.fullmatch(r"[a-f0-9]{32}", i)][:50]
        q = q.where(Job.id.in_(id_list))
    else:
        q = q.where(Job.status.in_(ACTIVE)).limit(50)
    return {"items": [_job_out(j) for j in db.scalars(q.order_by(Job.created_at.desc()))]}


def _own_job(db: Session, user: User, job_id: str) -> Job:
    job = db.get(Job, job_id) if re.fullmatch(r"[a-f0-9]{32}", job_id) else None
    if not job or job.user_id != user.id:
        raise HTTPException(404, detail={"code": "not_found", "message": "Descarga no encontrada."})
    return job


@router.get("/downloads/{job_id}")
def get_download(job_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return {"job": _job_out(_own_job(db, user, job_id))}


@router.post("/downloads/{job_id}/cancel")
def cancel_download(job_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    job = _own_job(db, user, job_id)
    if not manager.cancel(job.id):
        raise HTTPException(409, detail={"code": "not_active", "message": "La descarga ya no está activa."})
    db.expire_all()
    return {"job": _job_out(db.get(Job, job.id))}


@router.post("/downloads/{job_id}/retry")
async def retry_download(job_id: str, request: Request, user: User = Depends(current_user),
                         db: Session = Depends(get_db)):
    enforce_rate(request, "download", _limits()["downloads_per_minute"])
    job = _own_job(db, user, job_id)
    if job.status not in ("failed", "canceled", "expired"):
        raise HTTPException(409, detail={"code": "not_retryable", "message": "Esta descarga no se puede reintentar."})
    active = db.scalar(select(Job).where(Job.user_id == user.id, Job.canonical_key == job.canonical_key,
                                         Job.status.in_(ACTIVE)))
    if active:
        return {"job": _job_out(active), "deduplicated": True}
    check_quotas(db, user, manager.queue_size(), storage_usage_bytes())
    job.status, job.error, job.progress, job.downloaded_bytes = "queued", None, 0.0, 0
    job.file_path = job.file_name = None
    job.file_size = job.finished_at = None
    db.commit()
    await manager.enqueue(job.id, 1 if user_plan(user)["name"] == "premium" else 5)
    return {"job": _job_out(job)}


@router.get("/downloads/{job_id}/file")
def download_file(job_id: str, inline: bool = False, user: User = Depends(current_user),
                  db: Session = Depends(get_db)):
    job = _own_job(db, user, job_id)
    if job.status != "completed" or not job.file_path:
        raise HTTPException(409, detail={"code": "not_ready", "message": "El archivo no está disponible."})
    path = Path(job.file_path).resolve()
    root = get_settings().downloads_dir.resolve()
    if root not in path.parents or not path.is_file():
        raise HTTPException(410, detail={"code": "expired", "message": "El archivo expiró. Vuelve a descargarlo."})
    ext = path.suffix.lstrip(".").lower()
    name = job.file_name or path.name
    ascii_name = re.sub(r"[^A-Za-z0-9._ -]", "_", name)[:150] or f"video.{ext}"
    disp = "inline" if inline else "attachment"
    headers = {"Content-Disposition": f"{disp}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}",
               "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"}
    # FileResponse transmite por bloques (sin cargar el archivo en RAM) y admite Range (descargas reanudables).
    return FileResponse(path, media_type=MIME.get(ext, "application/octet-stream"), headers=headers)


# ---------------------------------------------------------------- historial
@router.get("/history")
def history(page: int = Query(1, ge=1, le=1000), size: int = Query(20, ge=1, le=100),
            user: User = Depends(current_user), db: Session = Depends(get_db)):
    q = select(Job).where(Job.user_id == user.id, Job.hidden.is_(False)).order_by(Job.created_at.desc())
    rows = db.scalars(q.offset((page - 1) * size).limit(size + 1)).all()
    return {"items": [_job_out(j) for j in rows[:size]], "page": page, "has_more": len(rows) > size}


@router.delete("/history/{job_id}")
def delete_history(job_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    job = _own_job(db, user, job_id)
    if job.status in ACTIVE:
        manager.cancel(job.id)
    job.hidden = True
    return {"ok": True}


@router.delete("/history")
def clear_history(user: User = Depends(current_user), db: Session = Depends(get_db)):
    for job in db.scalars(select(Job).where(Job.user_id == user.id, Job.hidden.is_(False))):
        if job.status in ACTIVE:
            manager.cancel(job.id)
        job.hidden = True
    return {"ok": True}


# ---------------------------------------------------------------- anuncios por descarga
@router.post("/ads/gate")
def ads_gate(body: GateIn, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    enforce_rate(request, "adgate", 30)
    result = metadata.cache.get(body.token)
    if result is None:
        raise HTTPException(410, detail={"code": "analysis_expired",
                                         "message": "El análisis expiró. Analiza el enlace de nuevo."})
    if result.option(body.option_id) is None:
        raise HTTPException(404, detail={"code": "option_not_found", "message": "Esa opción no está disponible."})
    return adgate.create(db, user, body.token, body.option_id)


@router.post("/ads/gate/{gate_id}/start/{index}")
def ads_start(gate_id: str, index: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return adgate.start(db, user, gate_id, index)


@router.post("/ads/gate/{gate_id}/complete/{index}")
def ads_complete(gate_id: str, index: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return adgate.complete(db, user, gate_id, index)


# ---------------------------------------------------------------- Premium / pagos
@router.get("/billing/status")
def billing_status(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return billing.status_for(db, user)


@router.post("/billing/checkout")
def billing_checkout(request: Request, body: CheckoutIn | None = None, user: User = Depends(current_user),
                     db: Session = Depends(get_db)):
    enforce_rate(request, "checkout", 5)
    return {"url": billing.create_checkout(db, user, body.provider if body else None)}


@router.get("/billing/paypal/return", include_in_schema=False)
def paypal_return(request: Request, subscription_id: str | None = Query(default=None, max_length=64),
                  user: User = Depends(current_user), db: Session = Depends(get_db)):
    """PayPal redirige aquí tras aprobar el pago. Se verifica con la API y se vuelve a la página Premium."""
    from fastapi.responses import RedirectResponse
    from ..services import paypal
    if not subscription_id or not re.fullmatch(r"I-[A-Z0-9]{6,40}", subscription_id):
        return RedirectResponse("/#/premium?checkout=error", 303)
    try:
        paypal.confirm_return(db, user, subscription_id)
    except FriendlyError as e:
        log_error("billing", f"PayPal retorno: {e.code}", detail=e.message, user_id=user.id)
        return RedirectResponse(f"/#/premium?checkout=error&code={e.code}", 303)
    return RedirectResponse("/#/premium?checkout=success", 303)


@router.post("/billing/cancel")
def billing_cancel(user: User = Depends(current_user), db: Session = Depends(get_db)):
    billing.cancel(db, user)
    return billing.status_for(db, user)


@router.get("/billing/paddle/config")
def paddle_config():
    """Token PÚBLICO de cliente para Paddle.js (no es secreto: Paddle lo diseña para el navegador)."""
    from ..services import paddle
    return paddle.public_config()


@router.post("/billing/paddle/confirm/{transaction_id}")
def paddle_confirm(transaction_id: str, request: Request, user: User = Depends(current_user),
                   db: Session = Depends(get_db)):
    from ..services import paddle
    enforce_rate(request, "paddle_confirm", 30)
    paddle.confirm(db, user, transaction_id)
    return billing.status_for(db, user)


@router.post("/billing/paddle/webhook", include_in_schema=False)
async def paddle_webhook(request: Request, db: Session = Depends(get_db)):
    from ..services import paddle
    payload = await request.body()
    if len(payload) > 512 * 1024:
        raise HTTPException(413)
    return await asyncio.to_thread(paddle.handle_webhook, db, payload, request.headers.get("paddle-signature"))


@router.post("/billing/paypal/webhook", include_in_schema=False)
async def paypal_webhook(request: Request, db: Session = Depends(get_db)):
    from ..services import paypal
    payload = await request.body()
    if len(payload) > 512 * 1024:
        raise HTTPException(413)
    return await asyncio.to_thread(paypal.handle_webhook, db, payload, request.headers)


@router.post("/billing/confirm/{session_id}")
def billing_confirm(session_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    if not re.fullmatch(r"cs_[A-Za-z0-9_]{10,200}", session_id):
        raise HTTPException(400, detail={"code": "bad_session", "message": "Sesión de pago inválida."})
    return billing.confirm_checkout(db, user, session_id)


@router.post("/billing/portal")
def billing_portal(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return {"url": billing.portal_url(db, user)}


@router.post("/billing/restore")
def billing_restore(body: RestoreIn, request: Request, user: User = Depends(current_user),
                    db: Session = Depends(get_db)):
    enforce_rate(request, "restore", 5)  # evita adivinar códigos por fuerza bruta
    return billing.restore(db, user, body.code)


@router.post("/billing/webhook", include_in_schema=False)
async def billing_webhook(request: Request, db: Session = Depends(get_db)):
    payload = await request.body()
    if len(payload) > 512 * 1024:
        raise HTTPException(413)
    return billing.handle_webhook(db, payload, request.headers.get("stripe-signature"))


# ---------------------------------------------------------------- licencias de la app de escritorio
def _device_user(db: Session, device_id: str, request: Request | None = None, create: bool = False) -> User | None:
    """Cada instalación de la app es un "dispositivo": un usuario cuyo id deriva de su identificador secreto."""
    import hashlib
    uid = hashlib.sha256(f"device:{device_id}".encode()).hexdigest()[:32]
    user = db.get(User, uid)
    if user is None and create:
        user = User(id=uid, last_ip=client_ip(request) if request else None, note="app de escritorio")
        db.add(user)
        db.commit()
    return user


def _license_view(db: Session, user: User | None) -> dict:
    if user is None:
        return {"active": False, "current_period_end": None, "provider": None}
    st = billing.status_for(db, user)
    sub = st["subscription"] or {}
    return {"active": st["premium"], "current_period_end": sub.get("current_period_end"),
            "provider": sub.get("provider")}


@router.post("/license/activate")
def license_activate(body: LicenseIn, request: Request, db: Session = Depends(get_db)):
    enforce_rate(request, "license", 10)
    if not body.code:
        raise FriendlyError("invalid_code", "Escribe tu código de acceso.", 400)
    user = _device_user(db, body.device_id, request, create=True)
    if user.blocked:
        raise FriendlyError("blocked", "Este dispositivo fue bloqueado.", 403)
    billing.restore(db, user, body.code)  # valida el código y el máximo de dispositivos
    return _license_view(db, user)


@router.post("/license/status")
def license_status(body: LicenseIn, request: Request, db: Session = Depends(get_db)):
    enforce_rate(request, "license_status", 30)
    user = _device_user(db, body.device_id)
    return _license_view(db, None if user is None or user.blocked else user)


@router.post("/license/deactivate")
def license_deactivate(body: LicenseIn, request: Request, db: Session = Depends(get_db)):
    enforce_rate(request, "license", 10)
    user = _device_user(db, body.device_id)
    if user is not None and user.subscription_id:
        user.subscription_id = None  # libera el puesto para otro dispositivo
        db.commit()
    return {"active": False}


@router.get("/desktop/latest")
def desktop_latest():
    s = get_settings()
    return {"version": s.desktop_latest_version or None, "url": s.desktop_download_url or None}
