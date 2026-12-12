"""Limitador de solicitudes, firma de cookies, identidad del visitante, sesión de admin y bloqueos por abuso."""
from __future__ import annotations

import base64
import collections
import datetime as dt
import hashlib
import hmac
import ipaddress
import threading
import time

from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from .config import get_settings
from .db import IpBlock, User, get_db, new_id, session_scope, utcnow

VISITOR_COOKIE = "vdp_uid"
ADMIN_COOKIE = "vdp_admin"
ADMIN_SESSION_SECONDS = 8 * 3600


# ---------------------------------------------------------------- firma
def sign(value: str) -> str:
    mac = hmac.new(get_settings().secret_key.encode(), value.encode(), hashlib.sha256).digest()
    return f"{value}.{base64.urlsafe_b64encode(mac[:18]).decode().rstrip('=')}"


def unsign(token: str | None) -> str | None:
    if not token or "." not in token:
        return None
    value = token.rsplit(".", 1)[0]
    return value if hmac.compare_digest(sign(value), token) else None


# ---------------------------------------------------------------- IP cliente
def client_ip(request: Request) -> str:
    ip = request.client.host if request.client else "0.0.0.0"
    s = get_settings()
    if s.trust_proxy_headers:
        xff = request.headers.get("x-forwarded-for")
        trusted = request.headers.get(s.client_ip_header) if s.client_ip_header else None
        if trusted:
            ip = trusted.strip()
        elif xff:
            ip = xff.split(",")[0].strip()
        elif request.headers.get("x-real-ip"):
            ip = request.headers["x-real-ip"].strip()
    try:
        addr = ipaddress.ip_address(ip)
        if addr.version == 6:  # agrupa IPv6 por /64 para que no se evada rotando direcciones
            return str(ipaddress.ip_network(f"{ip}/64", strict=False).network_address) + "/64"
    except ValueError:
        pass
    return ip


# ---------------------------------------------------------------- rate limit
class RateLimiter:
    """Ventana deslizante en memoria. Para varias instancias, sustituir por Redis (misma interfaz)."""

    def __init__(self):
        self._hits: dict[tuple[str, str], collections.deque] = collections.defaultdict(collections.deque)
        self._lock = threading.Lock()
        self.rejections: dict[str, collections.deque] = collections.defaultdict(collections.deque)

    def hit(self, bucket: str, key: str, limit: int, window: float = 60.0) -> tuple[bool, float]:
        now = time.monotonic()
        with self._lock:
            q = self._hits[(bucket, key)]
            while q and q[0] <= now - window:
                q.popleft()
            if len(q) >= limit:
                return False, window - (now - q[0])
            q.append(now)
            if len(self._hits) > 100_000:
                self._hits.clear()
            return True, 0.0

    def record_rejection(self, ip: str) -> int:
        now = time.monotonic()
        with self._lock:
            q = self.rejections[ip]
            q.append(now)
            while q and q[0] <= now - 3600:
                q.popleft()
            return len(q)

    def reset(self):
        with self._lock:
            self._hits.clear()
            self.rejections.clear()


limiter = RateLimiter()


def enforce_rate(request: Request, bucket: str, limit: int) -> None:
    from ..services.settings_service import runtime_settings
    ip = client_ip(request)
    ok, retry = limiter.hit(bucket, ip, limit)
    if not ok:
        count = limiter.record_rejection(ip)
        abuse = runtime_settings.get("abuse")
        if count >= abuse["auto_block_threshold"]:
            block_ip(ip, "Bloqueo automático por exceso de solicitudes", minutes=abuse["auto_block_minutes"])
        raise HTTPException(429, detail={"code": "rate_limited",
                                         "message": f"Demasiadas solicitudes. Espera {int(retry) + 1} s."},
                            headers={"Retry-After": str(int(retry) + 1)})


# ---------------------------------------------------------------- bloqueos
_block_cache: dict[str, tuple[float, bool]] = {}


def block_ip(ip: str, reason: str, minutes: int | None = None) -> None:
    with session_scope() as db:
        row = db.get(IpBlock, ip) or IpBlock(ip=ip)
        row.reason = reason
        row.created_at = utcnow()
        row.expires_at = utcnow() + dt.timedelta(minutes=minutes) if minutes else None
        db.merge(row)
    _block_cache.pop(ip, None)


def unblock_ip(ip: str) -> None:
    with session_scope() as db:
        row = db.get(IpBlock, ip)
        if row:
            db.delete(row)
    _block_cache.pop(ip, None)


def is_ip_blocked(ip: str) -> bool:
    cached = _block_cache.get(ip)
    if cached and time.monotonic() - cached[0] < 10:
        return cached[1]
    with session_scope() as db:
        row = db.get(IpBlock, ip)
        blocked = bool(row and (row.expires_at is None or row.expires_at > utcnow()))
    _block_cache[ip] = (time.monotonic(), blocked)
    return blocked


# ---------------------------------------------------------------- visitante
def current_user(request: Request, response: Response, db: Session = Depends(get_db)) -> User:
    uid = unsign(request.cookies.get(VISITOR_COOKIE))
    user = db.get(User, uid) if uid else None
    ip = client_ip(request)
    if user is None:
        user = User(id=new_id(), last_ip=ip)
        db.add(user)
        db.commit()  # confirmar ya: no retener el bloqueo de escritura de SQLite durante la petición
    elif (utcnow() - (user.last_seen_at or utcnow())).total_seconds() > 60 or user.last_ip != ip:
        user.last_seen_at, user.last_ip = utcnow(), ip
        db.commit()
    if not uid or uid != user.id:
        response.set_cookie(VISITOR_COOKIE, sign(user.id), max_age=365 * 86400, httponly=True,
                            samesite="lax", secure=get_settings().cookie_secure, path="/")
    if user.blocked:
        raise HTTPException(403, detail={"code": "blocked", "message": "Tu acceso fue bloqueado por abuso."})
    from ..services.billing import is_premium
    user.effective_plan = "premium" if is_premium(db, user) else "free"  # atributo temporal (no se guarda)
    return user


# ---------------------------------------------------------------- admin
def admin_token() -> str:
    exp = int(time.time()) + ADMIN_SESSION_SECONDS
    return sign(f"admin:{exp}")


def require_admin(request: Request) -> None:
    s = get_settings()
    if not s.admin_password:
        raise HTTPException(503, detail={"code": "admin_disabled",
                                         "message": "Panel deshabilitado: define VDP_ADMIN_PASSWORD."})
    value = unsign(request.cookies.get(ADMIN_COOKIE))
    if not value or not value.startswith("admin:") or int(value.split(":")[1]) < time.time():
        raise HTTPException(401, detail={"code": "unauthorized", "message": "Inicia sesión como administrador."})
    # Protección CSRF para métodos que modifican estado
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-requested-with") != "vdp":
        raise HTTPException(403, detail={"code": "csrf", "message": "Solicitud no permitida."})


def check_admin_password(password: str) -> bool:
    expected = get_settings().admin_password
    return bool(expected) and hmac.compare_digest(password.encode(), expected.encode())
