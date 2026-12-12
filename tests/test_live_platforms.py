"""Pruebas EN VIVO contra las plataformas reales (requieren acceso a internet).

Se omiten por defecto. Ejecuta, con enlaces públicos que tengas derecho a descargar:

  VDP_LIVE=1 \\
  VDP_LIVE_TIKTOK=https://www.tiktok.com/@.../video/... \\
  VDP_LIVE_YOUTUBE=https://www.youtube.com/watch?v=... \\
  VDP_LIVE_FACEBOOK=https://www.facebook.com/watch/?v=... \\
  VDP_LIVE_INSTAGRAM=https://www.instagram.com/reel/.../ \\
  VDP_LIVE_PRIVATE_YOUTUBE=https://www.youtube.com/watch?v=<video privado> \\
  pytest tests/test_live_platforms.py -v

Cada plataforma se prueba con: análisis, descarga con audio (la resolución más baja), sin audio y MP3
cuando estén disponibles. Un enlace privado debe devolver un error claro.
"""
import os

import pytest

from conftest import wait_job

LIVE = os.environ.get("VDP_LIVE") == "1"
pytestmark = pytest.mark.skipif(not LIVE, reason="pruebas en vivo desactivadas (VDP_LIVE=1)")
PLATFORMS = ["tiktok", "youtube", "facebook", "instagram", "x", "vimeo", "dailymotion", "reddit", "pinterest"]


def _url(key):
    url = os.environ.get(f"VDP_LIVE_{key.upper()}")
    if not url:
        pytest.skip(f"define VDP_LIVE_{key.upper()}")
    return url


@pytest.mark.parametrize("key", PLATFORMS)
def test_platform_end_to_end(client, key):
    r = client.post("/api/analyze", json={"url": _url(key)})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["platform"]["key"] == key and data["options"]
    by_kind = {}
    for o in data["options"]:
        if not o["restricted"]:
            by_kind.setdefault(o["kind"], []).append(o)
    for kind, opts in by_kind.items():
        smallest = min(opts, key=lambda o: o["size_bytes"] or 10 ** 12)
        job = client.post("/api/downloads", json={"token": data["token"], "option_id": smallest["id"]}).json()["job"]
        job = wait_job(client, job["id"], timeout=600)
        assert job["status"] == "completed", (kind, job)
        head = client.get(job["download_url"], headers={"Range": "bytes=0-1023"})
        assert head.status_code == 206


@pytest.mark.parametrize("key", ["youtube", "tiktok", "instagram", "facebook"])
def test_private_content_is_rejected_clearly(client, key):
    url = os.environ.get(f"VDP_LIVE_PRIVATE_{key.upper()}")
    if not url:
        pytest.skip(f"define VDP_LIVE_PRIVATE_{key.upper()}")
    r = client.post("/api/analyze", json={"url": url})
    assert r.status_code >= 400
    assert r.json()["error"]["code"] in ("private", "login_required", "unavailable", "restricted", "age_restricted")
