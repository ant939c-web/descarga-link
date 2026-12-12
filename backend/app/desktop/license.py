"""Licencia Premium de la app de escritorio.

El usuario paga en la web (PayPal/Paddle), recibe su código de acceso VDP-XXXX-XXXX-XXXX y lo introduce
en la app. La app lo valida contra la web (`/api/license/*`), que lo cuenta como un dispositivo más
(máximo 3 por suscripción). El resultado se guarda en local y se revalida cada pocas horas; si no hay
internet se respeta un periodo de gracia de 7 días.

Nota honesta: cualquier comprobación dentro de un programa instalado puede ser alterada por alguien con
conocimientos técnicos. Esto protege el uso normal; el cobro real siempre ocurre en la web.
"""
from __future__ import annotations

import datetime as dt
import json
import secrets
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from ..core.config import get_settings

OFFLINE_GRACE = dt.timedelta(days=7)
REFRESH_SECONDS = 6 * 3600
_lock = threading.RLock()  # reentrante: refresh() llama a status() con el candado tomado
_cache: dict | None = None


class LicenseError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def _path() -> Path:
    return get_settings().data_dir / "license.json"


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def _load() -> dict:
    global _cache
    if _cache is None:
        try:
            _cache = json.loads(_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _cache = {}
        if not _cache.get("device_id"):
            _cache["device_id"] = secrets.token_urlsafe(32)
            _save(_cache)
    return _cache


def _save(data: dict) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(p)


def _server() -> str:
    url = get_settings().license_server.rstrip("/")
    if not url.startswith("https://") and not url.startswith("http://127.0.0.1"):
        raise LicenseError("no_server", "La app no tiene configurada la web de licencias.", 503)
    return url


def _post(path: str, body: dict, timeout: float = 15) -> dict:
    """Llamada a la web (se sustituye en las pruebas)."""
    req = urllib.request.Request(_server() + path, data=json.dumps(body).encode(), method="POST", headers={
        "Content-Type": "application/json", "Accept": "application/json",
        "User-Agent": f"VideoDownloaderPro-Desktop/{get_settings().app_version}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read()).get("error") or {}
        except ValueError:
            err = {}
        raise LicenseError(err.get("code", "error"), err.get("message", f"Error {e.code} de la web."), e.code)
    except (OSError, ValueError):
        raise LicenseError("offline", "No se pudo conectar con la web. Revisa tu internet.", 503)


def _parse(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(dt.timezone.utc).replace(tzinfo=None)
    except ValueError:
        return None


def _store_remote(data: dict, remote: dict) -> None:
    data.update({"active": bool(remote.get("active")), "period_end": remote.get("current_period_end"),
                 "provider": remote.get("provider"), "checked_at": _now().isoformat()})


def is_active() -> bool:
    with _lock:
        data = _load()
    if not data.get("active"):
        return False
    checked = _parse(data.get("checked_at"))
    if not checked or _now() - checked > OFFLINE_GRACE:
        return False  # demasiado tiempo sin poder validar con la web
    end = _parse(data.get("period_end"))
    return end is None or end + dt.timedelta(hours=12) > _now()


def status() -> dict:
    with _lock:
        data = dict(_load())
    return {"active": is_active(), "code_hint": data.get("code_hint"), "period_end": data.get("period_end"),
            "checked_at": data.get("checked_at"), "provider": data.get("provider"),
            "server": get_settings().license_server}


def activate(code: str) -> dict:
    with _lock:
        data = _load()
        remote = _post("/api/license/activate", {"code": code, "device_id": data["device_id"],
                                                 "device_name": "Windows"})
        _store_remote(data, remote)
        clean = "".join(ch for ch in code.upper() if ch.isalnum())
        data["code_hint"] = f"VDP-····-····-{clean[-4:]}" if len(clean) >= 4 else None
        _save(data)
    return status()


def refresh() -> dict:
    """Revalida con la web. Sin internet conserva el último estado (con el periodo de gracia)."""
    with _lock:
        data = _load()
        if not data.get("code_hint"):
            return status()
        try:
            remote = _post("/api/license/status", {"device_id": data["device_id"]})
        except LicenseError as e:
            if e.code == "offline" or e.status >= 500:
                return status()
            raise
        _store_remote(data, remote)
        _save(data)
    return status()


def deactivate() -> dict:
    with _lock:
        data = _load()
        try:
            _post("/api/license/deactivate", {"device_id": data["device_id"]})
        except LicenseError:
            pass  # aunque no haya internet se borra localmente
        for k in ("active", "period_end", "provider", "checked_at", "code_hint"):
            data.pop(k, None)
        _save(data)
    return status()


def start_background_refresh() -> None:
    def loop():
        while True:
            try:
                refresh()
            except Exception:  # noqa: BLE001 - nunca debe tumbar la app
                pass
            time.sleep(REFRESH_SECONDS)
    threading.Thread(target=loop, name="license-refresh", daemon=True).start()


def reset_cache_for_tests() -> None:
    global _cache
    _cache = None
