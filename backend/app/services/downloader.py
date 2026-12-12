"""Servicio de descarga: ejecuta yt-dlp en un hilo con hooks de progreso, cancelación y límites."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event

import yt_dlp
from yt_dlp.utils import DownloadCancelled

from ..core.urlguard import egress_guard
from ..platforms.base import PlatformAdapter
from . import fileproc
from .errors import FriendlyError, translate_ytdlp_error
from .ytdlp_opts import base_opts


class JobCanceled(Exception):
    pass


class JobTimedOut(Exception):
    pass


@dataclass
class LiveProgress:
    status: str = "queued"
    downloaded: int = 0
    total: int | None = None
    speed: float | None = None
    eta: int | None = None
    progress: float = 0.0
    parts: dict = field(default_factory=dict)
    updated: float = field(default_factory=time.monotonic)

    def snapshot(self) -> dict:
        return {"status": self.status, "downloaded_bytes": self.downloaded, "total_bytes": self.total,
                "speed": self.speed, "eta": self.eta, "progress": round(self.progress, 2)}


@dataclass
class DownloadRequest:
    job_id: str
    url: str
    adapter: PlatformAdapter
    format_spec: str
    kind: str
    ext: str
    strip_audio: bool
    extract_mp3: bool
    requires_merge: bool
    estimated_bytes: int | None
    max_filesize: int
    timeout: int
    workdir: Path
    allow_private: bool = False


def run_download(req: DownloadRequest, live: LiveProgress, cancel: Event) -> Path:
    started = time.monotonic()
    n_parts = req.format_spec.count("+") + 1

    def check():
        if cancel.is_set():
            raise DownloadCancelled("cancelado")
        if time.monotonic() - started > req.timeout:
            raise DownloadCancelled("timeout")

    def hook(d: dict):
        check()
        fid = (d.get("info_dict") or {}).get("format_id") or d.get("filename") or "0"
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            live.parts[fid] = (d.get("downloaded_bytes") or 0, total)
            live.status = "running"
        elif d["status"] == "finished":
            done = d.get("downloaded_bytes") or d.get("total_bytes") or live.parts.get(fid, (0, None))[0]
            live.parts[fid] = (done, done)
        downloaded = sum(p[0] for p in live.parts.values())
        totals = [p[1] for p in live.parts.values()]
        known_total = sum(t for t in totals if t)
        if len(live.parts) < n_parts or not all(totals):
            total = max(req.estimated_bytes or 0, known_total) or None
        else:
            total = known_total
        live.downloaded = downloaded
        live.total = total
        live.speed = d.get("speed")
        live.eta = d.get("eta")
        if total:
            live.progress = min(99.0, downloaded / total * 100)
        if downloaded > req.max_filesize:
            raise DownloadCancelled("too_large")
        live.updated = time.monotonic()

    def pp_hook(d: dict):
        check()
        if d.get("status") == "started":
            live.status = "processing"
            live.speed = None
            live.eta = None

    opts = base_opts(req.adapter)
    opts.update({
        "format": req.format_spec,
        "paths": {"home": str(req.workdir), "temp": str(req.workdir / ".part")},
        "outtmpl": {"default": "%(title).90B [%(id)s].%(ext)s"},
        "progress_hooks": [hook],
        "postprocessor_hooks": [pp_hook],
        "max_filesize": req.max_filesize,
        "continuedl": True,
        "part": True,
        "writethumbnail": False,
        "keepvideo": False,
    })
    if req.requires_merge:
        opts["merge_output_format"] = req.ext if req.ext in ("mp4", "webm", "mkv") else "mkv"
    if req.extract_mp3:
        opts["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3",
                                   "preferredquality": "192"}]

    req.workdir.mkdir(parents=True, exist_ok=True)
    try:
        with egress_guard(allow_private=req.allow_private):
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(req.url, download=True)
    except DownloadCancelled as e:
        reason = str(e)
        if "timeout" in reason:
            raise JobTimedOut() from e
        if "too_large" in reason:
            raise FriendlyError("too_large", "El archivo supera el tamaño máximo permitido.") from e
        raise JobCanceled() from e
    except yt_dlp.utils.YoutubeDLError as e:
        if cancel.is_set():
            raise JobCanceled() from e
        raise translate_ytdlp_error(str(e)) from e

    if info.get("_type") == "playlist":
        info = next((e for e in info.get("entries") or [] if e), {})
    downloads = info.get("requested_downloads") or []
    path = Path(downloads[0]["filepath"]) if downloads and downloads[0].get("filepath") else None
    if path is None or not path.exists():
        candidates = [p for p in req.workdir.iterdir() if p.is_file() and not p.name.startswith(".")]
        if not candidates:
            if any("max-filesize" in w or "larger than max" in w for w in opts["logger"].warnings):
                raise FriendlyError("too_large", "El archivo supera el tamaño máximo permitido.")
            raise FriendlyError("no_output", "La descarga terminó sin generar un archivo.")
        path = max(candidates, key=lambda p: p.stat().st_size)
    if path.stat().st_size == 0:
        # yt-dlp omite (sin error) los formatos que superan max_filesize
        raise FriendlyError("too_large", "El archivo supera el tamaño máximo permitido.")

    check()
    if req.strip_audio:
        live.status = "processing"
        path = fileproc.strip_audio(path, timeout=max(60, req.timeout - int(time.monotonic() - started)))
    probed = fileproc.validate_output(path, expect_video=req.kind != "audio")
    if req.kind == "video_noaudio" and probed["has_audio"]:
        raise FriendlyError("processing", "No se pudo generar la versión sin audio.")
    if path.stat().st_size > req.max_filesize:
        raise FriendlyError("too_large", "El archivo supera el tamaño máximo permitido.")
    return path
