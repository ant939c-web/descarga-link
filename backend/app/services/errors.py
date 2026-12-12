"""Registro de errores (archivo + base de datos) y traducción de errores de yt-dlp a mensajes claros."""
from __future__ import annotations

import logging
import re
import traceback
from logging.handlers import RotatingFileHandler

from ..core.config import get_settings
from ..core.db import ErrorLog, session_scope

logger = logging.getLogger("vdp")


def setup_logging() -> None:
    s = get_settings()
    s.log_file.parent.mkdir(parents=True, exist_ok=True)
    if logger.handlers:
        return
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    fh = RotatingFileHandler(s.log_file, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    logger.addHandler(fh)
    logger.addHandler(sh)
    logger.setLevel(logging.INFO)


def log_error(source: str, message: str, *, detail: str | None = None, platform: str | None = None,
              url: str | None = None, user_id: str | None = None, ip: str | None = None,
              exc: BaseException | None = None) -> None:
    if exc is not None and detail is None:
        detail = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[-8000:]
    logger.warning("[%s] %s %s %s", source, platform or "-", message, url or "")
    try:
        with session_scope() as db:
            db.add(ErrorLog(source=source, message=message[:2000], detail=detail, platform=platform,
                            url=(url or "")[:2048] or None, user_id=user_id, ip=ip))
    except Exception:  # nunca romper el flujo por el log
        logger.exception("No se pudo guardar el error en la base de datos")


class FriendlyError(Exception):
    """Error con código estable y mensaje para el usuario."""

    def __init__(self, code: str, message: str, status: int = 422):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


_RULES: list[tuple[str, str, str]] = [
    (r"drm", "drm", "Este contenido está protegido con DRM y no se puede descargar."),
    (r"private video|this video is private|is private|cuenta privada|private account",
     "private", "El contenido es privado. Solo se pueden procesar publicaciones públicas."),
    (r"sign in to confirm your age|age[- ]restricted|inappropriate for some users",
     "age_restricted", "El contenido tiene restricción de edad y requiere iniciar sesión; no se procesa."),
    (r"login required|log in|sign in|requires authentication|cookies|rate-limit reached or login",
     "login_required", "La plataforma exige iniciar sesión para este contenido. Por seguridad no usamos "
                       "cuentas ni cookies de terceros, así que no está disponible."),
    (r"members[- ]only|join this channel|premium|paywall|purchase|rental|subscriber",
     "paid", "El contenido es de pago o exclusivo para miembros y no se puede descargar."),
    (r"not available in your country|geo.?restrict|blocked in your country",
     "geo_blocked", "El contenido no está disponible desde la región del servidor."),
    (r"live event|is live|currently live|livestream|live stream",
     "live", "Las transmisiones en vivo no se pueden descargar."),
    (r"no video|there is no video|no media found|does not contain (a )?video|no formats|"
     r"requested format is not available", "no_video", "No se encontró un video descargable en ese enlace."),
    (r"unsupported url|no suitable extractor", "unsupported", "El enlace no corresponde a un video compatible."),
    (r"http error 403|forbidden|http error 401", "restricted",
     "El contenido no es accesible públicamente (privado o restringido) y no se puede descargar."),
    (r"removed|deleted|unavailable|does not exist|404|not found|copyright",
     "unavailable", "El video no existe, fue eliminado o no está disponible."),
    (r"429|too many requests|rate.?limit", "upstream_rate_limited",
     "La plataforma está limitando solicitudes. Intenta de nuevo en unos minutos."),
    (r"bloqueada hacia una dirección no pública|egress", "blocked_network",
     "El enlace intentó acceder a una red interna y fue bloqueado."),
    (r"file is larger than max-filesize|larger than max", "too_large",
     "El archivo supera el tamaño máximo permitido."),
    (r"timed? ?out|connection|network|unable to download webpage|ssl|resolve", "network",
     "No se pudo conectar con la plataforma. Intenta de nuevo."),
]


def translate_ytdlp_error(message: str) -> FriendlyError:
    text = re.sub(r"\x1b\[[0-9;]*m", "", message or "")
    low = text.lower()
    for pattern, code, friendly in _RULES:
        if re.search(pattern, low):
            return FriendlyError(code, friendly)
    return FriendlyError("extract_failed", "No se pudo obtener información de este enlace.")
