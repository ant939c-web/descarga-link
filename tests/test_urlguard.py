"""Validación de URL y protección SSRF."""
import socket

import pytest

from app.core import urlguard
from app.core.urlguard import UrlValidationError, egress_guard, is_public_ip, normalize_url


@pytest.mark.parametrize("ip,public", [
    ("8.8.8.8", True), ("1.1.1.1", True), ("127.0.0.1", False), ("10.0.0.5", False), ("192.168.1.1", False),
    ("172.16.0.1", False), ("169.254.169.254", False), ("0.0.0.0", False), ("100.64.0.1", False),
    ("::1", False), ("fe80::1", False), ("fc00::1", False), ("::ffff:127.0.0.1", False),
    ("2606:4700:4700::1111", True), ("224.0.0.1", False),
])
def test_is_public_ip(ip, public):
    assert is_public_ip(ip) is public


@pytest.mark.parametrize("raw", [
    "ftp://youtube.com/x", "file:///etc/passwd", "javascript:alert(1)", "gopher://x.com/",
    "https://user:pass@youtube.com/watch?v=1", "https://youtube.com:8080/x", "https://10.0.0.1/x",
    "https://[::1]/x", "https://localhost/x", "https://intranet.local/x", "https://metadata.internal/x",
    "https://" + "a" * 3000 + ".com/", "https://exa mple.com/", "no es un enlace", "",
])
def test_rejects_bad_urls(raw):
    with pytest.raises(UrlValidationError):
        normalize_url(raw)


def test_normalizes_shared_text():
    assert normalize_url("Mira esto https://www.tiktok.com/@a/video/123?is_from_webapp=1 !!") == \
        "https://www.tiktok.com/@a/video/123?is_from_webapp=1"
    assert normalize_url("youtu.be/abc") == "https://youtu.be/abc"


def test_egress_guard_blocks_private_resolution(monkeypatch):
    def fake(host, *a, **k):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 443))]
    monkeypatch.setattr(urlguard, "_orig_getaddrinfo", fake)
    with egress_guard():
        with pytest.raises(urlguard.EgressBlocked):
            socket.getaddrinfo("rebind.example.com", 443)
    # fuera del guard (otros hilos/servidor) no se filtra
    assert socket.getaddrinfo("rebind.example.com", 443)[0][4][0] == "10.1.2.3"


def test_dns_rebinding_to_private_rejected(monkeypatch):
    monkeypatch.setattr(urlguard, "_orig_getaddrinfo",
                        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))])
    with pytest.raises(UrlValidationError):
        urlguard.assert_resolves_public("evil.example.com")
