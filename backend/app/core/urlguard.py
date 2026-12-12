"""Validación de URLs y protección contra SSRF.

Dos capas:
1. `validate_public_url`: valida esquema/host/puerto y resuelve DNS rechazando IPs privadas.
2. `egress_guard`: durante la extracción/descarga (yt-dlp corre en un hilo) se parchea
   `socket.getaddrinfo` de forma *thread-local* para que CUALQUIER conexión saliente del
   hilo (redirecciones, CDNs, segmentos HLS) se rechace si resuelve a una IP no pública.
   Esto cubre el caso de DNS rebinding y redirecciones hacia servicios internos.
"""
from __future__ import annotations

import ipaddress
import re
import socket
import threading
from contextlib import contextmanager
from urllib.parse import urlsplit, urlunsplit

MAX_URL_LENGTH = 2048
ALLOWED_SCHEMES = {"http", "https"}
ALLOWED_PORTS = {None, 80, 443}
_HOST_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


class UrlValidationError(ValueError):
    pass


class DnsError(UrlValidationError):
    pass


def is_public_ip(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_global and not (addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_multicast
                                   or addr.is_reserved or addr.is_unspecified)


def normalize_url(raw: str) -> str:
    """Limpia espacios, agrega https:// si falta y valida la sintaxis. NO resuelve DNS."""
    if not isinstance(raw, str):
        raise UrlValidationError("El enlace no es válido.")
    url = raw.strip()
    # Muchas apps comparten "texto + enlace": extrae la primera URL.
    m = re.search(r"https?://\S+", url)
    if m:
        url = m.group(0)
    elif re.match(r"^[\w.-]+\.[a-z]{2,}/", url, re.I):
        url = "https://" + url
    url = url.rstrip(").,;'\"»")
    if len(url) > MAX_URL_LENGTH:
        raise UrlValidationError("El enlace es demasiado largo.")
    if any(c in url for c in "\r\n\t\x00 "):
        raise UrlValidationError("El enlace contiene caracteres no permitidos.")
    parts = urlsplit(url)
    if parts.scheme.lower() not in ALLOWED_SCHEMES:
        raise UrlValidationError("Solo se aceptan enlaces http o https.")
    if parts.username or parts.password:
        raise UrlValidationError("No se permiten credenciales dentro del enlace.")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise UrlValidationError("El enlace no tiene un dominio válido.")
    try:
        port = parts.port
    except ValueError:
        raise UrlValidationError("Puerto inválido en el enlace.")
    if _test_hosts_enabled() and host == "127.0.0.1":  # solo pruebas automatizadas
        return urlunsplit((parts.scheme.lower(), f"{host}:{port}" if port else host, parts.path or "/",
                           parts.query, ""))
    if port not in ALLOWED_PORTS:
        raise UrlValidationError("Puerto no permitido.")
    if _is_ip_literal(host):
        raise UrlValidationError("No se permiten direcciones IP directas; usa el enlace de la plataforma.")
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        raise UrlValidationError("Dominio inválido.")
    if not _HOST_RE.match(host) or host.endswith((".local", ".internal", ".localhost", ".lan", ".home.arpa")):
        raise UrlValidationError("Dominio inválido o interno.")
    netloc = host if port is None else f"{host}:{port}"
    return urlunsplit((parts.scheme.lower(), netloc, parts.path or "/", parts.query, ""))


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def _test_hosts_enabled() -> bool:
    from .config import get_settings
    return get_settings().enable_test_adapter


def assert_resolves_public(host: str) -> None:
    try:
        infos = _orig_getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise DnsError("No se pudo resolver el dominio del enlace. Verifica que esté bien escrito.")
    if not infos:
        raise UrlValidationError("No se pudo resolver el dominio del enlace.")
    for info in infos:
        if not is_public_ip(info[4][0]):
            raise UrlValidationError("El enlace apunta a una red privada o interna y fue bloqueado.")


# ---------------------------------------------------------------- egress guard
_orig_getaddrinfo = socket.getaddrinfo
_state = threading.local()
_installed = False
_install_lock = threading.Lock()


class EgressBlocked(OSError):
    pass


def _guarded_getaddrinfo(host, *args, **kwargs):
    infos = _orig_getaddrinfo(host, *args, **kwargs)
    if getattr(_state, "active", False) and not getattr(_state, "allow_private", False):
        safe = [i for i in infos if is_public_ip(i[4][0])]
        if not safe:
            raise EgressBlocked(f"Conexión bloqueada hacia una dirección no pública ({host}).")
        return safe
    return infos


def install_egress_guard() -> None:
    global _installed
    with _install_lock:
        if not _installed:
            socket.getaddrinfo = _guarded_getaddrinfo
            _installed = True


@contextmanager
def egress_guard(allow_private: bool = False):
    """Activa el filtro de IPs para el hilo actual."""
    install_egress_guard()
    prev = getattr(_state, "active", False), getattr(_state, "allow_private", False)
    _state.active, _state.allow_private = True, allow_private
    try:
        yield
    finally:
        _state.active, _state.allow_private = prev
