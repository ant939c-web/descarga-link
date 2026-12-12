"""API exclusiva de la app de escritorio (solo se monta con VDP_DESKTOP=true, en 127.0.0.1)."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import urllib.request
import webbrowser
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..core.config import get_settings
from ..core.db import Job, User, get_db
from ..core.security import current_user
from ..desktop import license as lic

router = APIRouter(prefix="/api/desktop")
_saved: dict[str, str] = {}  # job_id -> ruta guardada (para no duplicar copias)
_update: dict = {}


class CodeIn(BaseModel):
    code: str = Field(min_length=10, max_length=40)


def save_dir() -> Path:
    s = get_settings()
    return Path(s.desktop_save_dir) if s.desktop_save_dir else Path.home() / "Downloads" / "Video Downloader Pro"


_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def safe_name(name: str) -> str:
    name = _BAD.sub("_", name).strip(" .") or "video"
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    if stem.upper() in _RESERVED:
        stem = f"_{stem}"
    stem = stem[:150]
    return f"{stem}.{ext}" if ext else stem


def _unique(folder: Path, name: str) -> Path:
    target = folder / name
    stem, suffix = target.stem, target.suffix
    n = 2
    while target.exists():
        target = folder / f"{stem} ({n}){suffix}"
        n += 1
    return target


def _open(args: list[str] | None, folder: Path) -> None:
    try:
        if sys.platform == "win32":
            if args:
                subprocess.Popen(["explorer", *args])  # noqa: S603,S607 - argumentos fijos, sin shell
            else:
                os.startfile(folder)  # type: ignore[attr-defined]  # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", *(args or [str(folder)])])  # noqa: S603,S607
        else:
            subprocess.Popen(["xdg-open", str(folder)])  # noqa: S603,S607
    except OSError:
        raise HTTPException(500, detail={"code": "open_failed", "message": "No se pudo abrir la carpeta."})


def _job(db: Session, user: User, job_id: str) -> Job:
    job = db.get(Job, job_id) if re.fullmatch(r"[a-f0-9]{32}", job_id) else None
    if not job or job.user_id != user.id or job.hidden:
        raise HTTPException(404, detail={"code": "not_found", "message": "Descarga no encontrada."})
    return job


# ---------------------------------------------------------------- información
@router.get("/info")
def info():
    s = get_settings()
    return {"version": s.app_version, "save_dir": str(save_dir()), "license": lic.status(),
            "update": _update or None, "server": s.license_server}


# ---------------------------------------------------------------- archivos
@router.post("/save/{job_id}")
def save(job_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    job = _job(db, user, job_id)
    if job.status != "completed" or not job.file_path:
        raise HTTPException(409, detail={"code": "not_ready", "message": "La descarga aún no ha terminado."})
    prev = _saved.get(job.id)
    if prev and Path(prev).exists():
        return {"path": prev, "name": Path(prev).name, "already": True}
    src = Path(job.file_path).resolve()
    if get_settings().downloads_dir.resolve() not in src.parents or not src.is_file():
        raise HTTPException(410, detail={"code": "expired", "message": "El archivo ya no está disponible; descárgalo de nuevo."})
    folder = save_dir()
    folder.mkdir(parents=True, exist_ok=True)
    target = _unique(folder, safe_name(job.file_name or src.name))
    shutil.copy2(src, target)
    _saved[job.id] = str(target)
    return {"path": str(target), "name": target.name, "already": False}


@router.post("/reveal/{job_id}")
def reveal(job_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    _job(db, user, job_id)
    path = _saved.get(job_id)
    folder = save_dir()
    if path and Path(path).exists() and sys.platform in ("win32", "darwin"):
        _open([f"/select,{path}"] if sys.platform == "win32" else ["-R", path], folder)
    else:
        folder.mkdir(parents=True, exist_ok=True)
        _open(None, folder)
    return {"ok": True}


@router.post("/open-folder")
def open_folder():
    folder = save_dir()
    folder.mkdir(parents=True, exist_ok=True)
    _open(None, folder)
    return {"ok": True}


# ---------------------------------------------------------------- enlaces externos (solo destinos fijos)
@router.post("/open/{target}")
def open_external(target: str):
    s = get_settings()
    base = s.license_server.rstrip("/")
    urls = {"premium": f"{base}/#/premium", "site": f"{base}/", "terms": f"{base}/terminos",
            "privacy": f"{base}/privacidad", "update": (_update or {}).get("url") or f"{base}/descargar-app"}
    url = urls.get(target)
    if not url or not url.startswith("https://"):
        raise HTTPException(404, detail={"code": "not_found", "message": "Enlace no disponible."})
    webbrowser.open(url)
    return {"ok": True}


# ---------------------------------------------------------------- licencia
def _lic_call(fn, *args):
    try:
        return fn(*args)
    except lic.LicenseError as e:
        raise HTTPException(e.status if 400 <= e.status < 600 else 400, detail={"code": e.code, "message": e.message})


@router.post("/license/activate")
def license_activate(body: CodeIn):
    return _lic_call(lic.activate, body.code)


@router.post("/license/refresh")
def license_refresh():
    return _lic_call(lic.refresh)


@router.post("/license/deactivate")
def license_deactivate():
    return lic.deactivate()


# ---------------------------------------------------------------- actualizaciones
def _version_tuple(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3]) or (0,)


def check_update() -> None:
    s = get_settings()
    try:
        req = urllib.request.Request(s.license_server.rstrip("/") + "/api/desktop/latest",
                                     headers={"Accept": "application/json",
                                              "User-Agent": f"VideoDownloaderPro-Desktop/{s.app_version}"})
        with urllib.request.urlopen(req, timeout=10) as r:
            data = json.loads(r.read())
    except Exception:  # noqa: BLE001 - sin internet simplemente no se avisa
        return
    latest = str(data.get("version") or "")
    if latest and _version_tuple(latest) > _version_tuple(s.app_version):
        url = str(data.get("url") or "")
        _update.update({"version": latest, "url": url if url.startswith("https://") else ""})


def start_update_check() -> None:
    if get_settings().license_server.startswith("https://"):
        threading.Thread(target=check_update, name="update-check", daemon=True).start()
