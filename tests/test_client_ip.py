"""IP real del visitante detrás de un proxy (Render/Cloudflare)."""
from starlette.requests import Request


def make(headers, host="10.0.0.5"):
    return Request({"type": "http", "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
                    "client": (host, 1234)})


def test_client_ip_header_preferred_over_spoofable_xff(monkeypatch):
    from app.core.config import get_settings
    from app.core.security import client_ip
    s = get_settings()
    monkeypatch.setattr(s, "trust_proxy_headers", True)
    monkeypatch.setattr(s, "client_ip_header", "true-client-ip")
    # el visitante intenta falsificar X-Forwarded-For; Render añade la IP real al final
    req = make({"x-forwarded-for": "1.2.3.4, 203.0.113.9", "true-client-ip": "203.0.113.9"})
    assert client_ip(req) == "203.0.113.9"
    # sin la cabecera de confianza se usa X-Forwarded-For como antes
    assert client_ip(make({"x-forwarded-for": "198.51.100.7"})) == "198.51.100.7"


def test_proxy_headers_ignored_when_not_trusted(monkeypatch):
    from app.core.config import get_settings
    from app.core.security import client_ip
    s = get_settings()
    monkeypatch.setattr(s, "trust_proxy_headers", False)
    monkeypatch.setattr(s, "client_ip_header", "true-client-ip")
    assert client_ip(make({"true-client-ip": "1.2.3.4", "x-forwarded-for": "1.2.3.4"})) == "10.0.0.5"
