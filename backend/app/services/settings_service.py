"""Configuración editable en caliente desde el panel admin (persistida en la tabla settings)."""
from __future__ import annotations

import copy
import threading
import time

from ..core.config import get_settings
from ..core.db import Setting, session_scope


def _defaults() -> dict:
    s = get_settings()
    return {
        "limits": {
            "max_concurrent_jobs": s.max_concurrent_jobs,
            "max_queue_size": s.max_queue_size,
            "max_filesize_mb": s.max_filesize_mb,
            "max_duration_seconds": s.max_duration_seconds,
            "job_timeout_seconds": s.job_timeout_seconds,
            "file_ttl_minutes": s.file_ttl_minutes,
            "storage_quota_mb": s.storage_quota_mb,
            "analyze_per_minute": 20,       # por IP
            "downloads_per_minute": 10,     # por IP
            "max_active_jobs_per_user": 3,
        },
        "plans": {
            "free": {"daily_downloads": 30, "max_filesize_mb": 1024, "max_height": 1080, "ads": True},
            "premium": {"daily_downloads": 500, "max_filesize_mb": 4096, "max_height": 4320, "ads": False},
        },
        "adapters": {},  # platform_key -> {"enabled": bool, "verified": bool}
        "ads": {
            "enabled": False,
            "slots": {
                "top_banner": {"enabled": False, "html": ""},
                "results": {"enabled": False, "html": ""},
                "footer": {"enabled": False, "html": ""},
                # anuncios que se muestran antes de cada descarga (si están vacíos se muestra el anuncio
                # propio de Premium)
                "download_1": {"enabled": False, "html": ""},
                "download_2": {"enabled": False, "html": ""},
            },
        },
        "abuse": {"auto_block_threshold": 60, "auto_block_minutes": 60},  # peticiones rechazadas/hora
        "monetization": {
            "ad_gate_enabled": True,     # usuarios gratuitos ven anuncios antes de descargar
            "ads_per_download": 2,
            "ad_seconds": 15,            # duración mínima de cada anuncio
        },
    }


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


class RuntimeSettings:
    _lock = threading.Lock()
    _cache: dict | None = None
    _ts = 0.0

    def all(self) -> dict:
        with self._lock:
            if self._cache is None or time.monotonic() - self._ts > 5:
                with session_scope() as db:
                    stored = {row.key: row.value for row in db.query(Setting).all()}
                RuntimeSettings._cache = _merge(_defaults(), stored)
                RuntimeSettings._ts = time.monotonic()
            return copy.deepcopy(self._cache)

    def get(self, section: str) -> dict:
        return self.all()[section]

    def update(self, section: str, value: dict) -> dict:
        if section not in _defaults():
            raise KeyError(section)
        with session_scope() as db:
            row = db.get(Setting, section)
            current = row.value if row else {}
            merged = _merge(current or {}, value)
            if row:
                row.value = merged
            else:
                db.add(Setting(key=section, value=merged))
        self.invalidate()
        return self.get(section)

    def invalidate(self):
        with self._lock:
            RuntimeSettings._cache = None


runtime_settings = RuntimeSettings()
