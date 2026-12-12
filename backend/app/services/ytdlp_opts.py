"""Opciones base de yt-dlp: sin cookies, sin login, sin descargadores externos, solo el extractor del adaptador."""
from __future__ import annotations

import shutil

from ..platforms.base import PlatformAdapter


class _QuietLogger:
    def __init__(self):
        self.warnings: list[str] = []

    def debug(self, msg):
        pass

    def info(self, msg):
        pass

    def warning(self, msg):
        self.warnings.append(str(msg))

    def error(self, msg):
        self.warnings.append(str(msg))


def js_runtimes() -> dict:
    rt = {}
    if shutil.which("deno"):
        rt["deno"] = {}
    if shutil.which("node"):
        rt["node"] = {}
    return rt


def base_opts(adapter: PlatformAdapter) -> dict:
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "logger": _QuietLogger(),
        "noplaylist": True,
        "playlist_items": "1",
        "allowed_extractors": list(adapter.extractors),
        # Seguridad / legalidad: nunca credenciales, cookies ni descargadores externos.
        "cookiefile": None,
        "cookiesfrombrowser": None,
        "usenetrc": False,
        "username": None,
        "password": None,
        "external_downloader": {},
        "hls_prefer_native": True,
        "allow_unplayable_formats": False,   # nunca formatos con DRM
        "check_formats": False,
        "socket_timeout": 20,
        "retries": 3,
        "fragment_retries": 5,
        "extractor_retries": 2,
        "geo_bypass": False,
        "concurrent_fragment_downloads": 4,
        "http_chunk_size": 10 * 1024 * 1024,
        "windowsfilenames": True,
        "trim_file_name": 120,
        "overwrites": True,
        "cachedir": False,
        "remote_components": set(),  # no descargar código remoto
    }
    rt = js_runtimes()
    if rt:
        opts["js_runtimes"] = rt
    opts.update(adapter.extra_ydl_opts)
    return opts
