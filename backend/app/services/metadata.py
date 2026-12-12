"""Servicio de metadatos: consulta la información real del contenido y construye las opciones de descarga.

Nunca se inventan resoluciones, tamaños ni duración: todo sale de lo que la plataforma reporta.
Si un tamaño no está disponible se calcula solo a partir del bitrate real reportado (marcado como
aproximado) o se deja como desconocido.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import yt_dlp

from ..core.config import get_settings
from ..core.urlguard import egress_guard
from ..platforms.base import PlatformAdapter
from .errors import FriendlyError, translate_ytdlp_error
from .ytdlp_opts import base_opts

_executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix="vdp-meta")
STANDARD_LABELS = {144: "144p", 240: "240p", 360: "360p", 480: "480p", 720: "720p HD", 1080: "1080p Full HD",
                   1440: "1440p 2K", 2160: "2160p 4K", 4320: "4320p 8K"}
MP3_KBPS = 192


@dataclass
class DownloadOption:
    id: str
    kind: str                 # video | video_noaudio | audio
    label: str
    ext: str
    format_spec: str          # ids de formato reales de yt-dlp, p.ej. "137+140"
    height: int | None = None
    width: int | None = None
    fps: float | None = None
    vcodec: str | None = None
    acodec: str | None = None
    size_bytes: int | None = None
    size_approx: bool = False
    has_audio: bool = True
    strip_audio: bool = False   # requiere quitar audio con FFmpeg
    extract_mp3: bool = False
    original: bool = False
    requires_merge: bool = False

    def public(self) -> dict:
        return {k: getattr(self, k) for k in ("id", "kind", "label", "ext", "height", "width", "fps", "vcodec",
                                               "acodec", "size_bytes", "size_approx", "has_audio", "original")}


@dataclass
class AnalysisResult:
    token: str
    platform: str
    content_type: dict
    url: str
    canonical_url: str
    webpage_url: str
    video_id: str | None
    title: str | None
    uploader: str | None
    duration: float | None
    thumbnail: str | None
    width: int | None
    height: int | None
    options: list[DownloadOption] = field(default_factory=list)
    created: float = field(default_factory=time.time)

    def option(self, option_id: str) -> DownloadOption | None:
        return next((o for o in self.options if o.id == option_id), None)


# ---------------------------------------------------------------- formatos
def _has(codec) -> bool | None:
    if codec is None:
        return None
    return codec != "none"


def _size(f: dict, duration: float | None) -> tuple[int | None, bool]:
    if f.get("filesize"):
        return int(f["filesize"]), False
    if f.get("filesize_approx"):
        return int(f["filesize_approx"]), True
    if f.get("tbr") and duration:
        return int(f["tbr"] * 1000 / 8 * duration), True
    return None, False


def _short_side(f: dict) -> int | None:
    w, h = f.get("width"), f.get("height")
    if w and h:
        return min(w, h)
    return h


def _usable(f: dict) -> bool:
    if f.get("has_drm"):
        return False
    if f.get("protocol") in ("mhtml", "websocket_frag", "f4m", "ism"):
        return False
    note = (f.get("format_note") or "").lower()
    if "storyboard" in note:
        return False
    return not (f.get("vcodec") == "none" and f.get("acodec") == "none")


def _video_rank(f: dict):
    ext_pref = {"mp4": 3, "webm": 2}.get(f.get("ext"), 1)
    avc = 1 if str(f.get("vcodec") or "").startswith(("avc", "h264")) else 0
    return (avc, ext_pref, f.get("fps") or 0, f.get("tbr") or 0, f.get("filesize") or 0)


def _audio_rank(f: dict, prefer_m4a: bool):
    ext_pref = 1 if (f.get("ext") in ("m4a", "mp4")) == prefer_m4a else 0
    return (ext_pref, f.get("abr") or f.get("tbr") or 0)


def _merged_ext(v: dict, a: dict) -> str:
    if v.get("ext") == "mp4" and a.get("ext") in ("m4a", "mp4"):
        return "mp4"
    if v.get("ext") == "webm" and a.get("ext") == "webm":
        return "webm"
    return "mkv"


def build_options(info: dict, adapter: PlatformAdapter) -> list[DownloadOption]:
    duration = info.get("duration")
    formats = [f for f in (info.get("formats") or [info]) if f.get("url") and _usable(f)]
    if not formats:
        return []

    progressive, video_only, audio_only = [], [], []
    for f in formats:
        hv, ha = _has(f.get("vcodec")), _has(f.get("acodec"))
        if hv is False:
            audio_only.append(f)
        elif ha is False:
            video_only.append(f)
        else:
            # códecs desconocidos (None) se tratan como formato combinado, igual que yt-dlp
            progressive.append(f)

    def best_audio(prefer_m4a: bool) -> dict | None:
        return max(audio_only, key=lambda a: _audio_rank(a, prefer_m4a)) if audio_only else None

    sides = sorted({s for f in progressive + video_only if (s := _short_side(f))}, reverse=True)
    options: list[DownloadOption] = []
    max_side = sides[0] if sides else None

    for side in sides:
        prog = [f for f in progressive if _short_side(f) == side]
        vonly = [f for f in video_only if _short_side(f) == side]
        label = STANDARD_LABELS.get(side, f"{side}p")
        is_orig = side == max_side

        # --- con audio
        opt = None
        if prog:
            f = max(prog, key=_video_rank)
            size, approx = _size(f, duration)
            opt = DownloadOption(id=f"v{side}", kind="video", label=label, ext=f.get("ext") or "mp4",
                                 format_spec=f["format_id"], height=f.get("height"), width=f.get("width"),
                                 fps=f.get("fps"), vcodec=f.get("vcodec"), acodec=f.get("acodec"),
                                 size_bytes=size, size_approx=approx)
        elif vonly and audio_only:
            v = max(vonly, key=_video_rank)
            a = best_audio(prefer_m4a=v.get("ext") == "mp4")
            vs, va = _size(v, duration)
            as_, aa = _size(a, duration)
            opt = DownloadOption(id=f"v{side}", kind="video", label=label, ext=_merged_ext(v, a),
                                 format_spec=f"{v['format_id']}+{a['format_id']}", height=v.get("height"),
                                 width=v.get("width"), fps=v.get("fps"), vcodec=v.get("vcodec"),
                                 acodec=a.get("acodec"), size_bytes=(vs + as_) if vs and as_ else None,
                                 size_approx=va or aa, requires_merge=True)
        if opt:
            opt.original = is_orig
            options.append(opt)

        # --- sin audio
        if vonly:
            v = max(vonly, key=_video_rank)
            size, approx = _size(v, duration)
            options.append(DownloadOption(id=f"n{side}", kind="video_noaudio", label=label, ext=v.get("ext") or "mp4",
                                          format_spec=v["format_id"], height=v.get("height"), width=v.get("width"),
                                          fps=v.get("fps"), vcodec=v.get("vcodec"), acodec="none",
                                          size_bytes=size, size_approx=approx, has_audio=False,
                                          original=is_orig))
        elif prog and _has(prog[0].get("acodec")) is not False:
            f = max(prog, key=_video_rank)
            size, approx = _size(f, duration)
            v_kbps = f.get("vbr")
            if v_kbps and duration:
                size, approx = int(v_kbps * 1000 / 8 * duration), True
            options.append(DownloadOption(id=f"n{side}", kind="video_noaudio", label=label, ext=f.get("ext") or "mp4",
                                          format_spec=f["format_id"], height=f.get("height"), width=f.get("width"),
                                          fps=f.get("fps"), vcodec=f.get("vcodec"), acodec="none",
                                          size_bytes=size, size_approx=True if size else False,
                                          has_audio=False, strip_audio=True, original=is_orig))

    # --- audio
    has_any_audio = bool(audio_only) or any(_has(f.get("acodec")) is not False for f in progressive)
    if has_any_audio and adapter.allow_audio_extraction:
        if audio_only:
            src = best_audio(prefer_m4a=True)
            spec = src["format_id"]
        else:
            src = min(progressive, key=lambda f: f.get("tbr") or 1e12)
            spec = src["format_id"]
        options.append(DownloadOption(
            id="mp3", kind="audio", label=f"MP3 {MP3_KBPS} kbps", ext="mp3", format_spec=spec,
            acodec="mp3", size_bytes=int(MP3_KBPS * 1000 / 8 * duration) if duration else None,
            size_approx=True, has_audio=True, extract_mp3=True))
        m4a = [a for a in audio_only if a.get("ext") == "m4a"]
        if m4a:
            a = max(m4a, key=lambda x: x.get("abr") or x.get("tbr") or 0)
            size, approx = _size(a, duration)
            abr = a.get("abr") or a.get("tbr")
            options.append(DownloadOption(
                id="m4a", kind="audio", label=f"Audio original M4A{f' {round(abr)} kbps' if abr else ''}",
                ext="m4a", format_spec=a["format_id"], acodec=a.get("acodec"), size_bytes=size,
                size_approx=approx))
    return options


# ---------------------------------------------------------------- caché
class AnalysisCache:
    def __init__(self):
        self._lock = threading.Lock()
        self._by_token: dict[str, AnalysisResult] = {}
        self._inflight: dict[str, asyncio.Future] = {}

    def ttl(self) -> float:
        return get_settings().analyze_cache_minutes * 60

    def get(self, token: str) -> AnalysisResult | None:
        with self._lock:
            r = self._by_token.get(token)
            if r and time.time() - r.created < self.ttl():
                return r
            self._by_token.pop(token, None)
            return None

    def put(self, r: AnalysisResult):
        with self._lock:
            self._by_token[r.token] = r
            if len(self._by_token) > 5000:
                for k, v in sorted(self._by_token.items(), key=lambda kv: kv[1].created)[:1000]:
                    self._by_token.pop(k, None)

    def find_thumb(self, token: str) -> str | None:
        r = self.get(token)
        return r.thumbnail if r else None


cache = AnalysisCache()


def make_token(canonical_url: str) -> str:
    key = get_settings().secret_key.encode()
    return hmac.new(key, canonical_url.encode(), hashlib.sha256).hexdigest()[:32]


def _extract(url: str, adapter: PlatformAdapter, allow_private: bool) -> dict:
    opts = base_opts(adapter)
    opts["skip_download"] = True
    with egress_guard(allow_private=allow_private):
        with yt_dlp.YoutubeDL(opts) as ydl:
            try:
                info = ydl.extract_info(url, download=False)
            except yt_dlp.utils.DownloadError as e:
                raise translate_ytdlp_error(str(e)) from e
            except yt_dlp.utils.YoutubeDLError as e:
                raise translate_ytdlp_error(str(e)) from e
            info = ydl.sanitize_info(info)
    if info.get("_type") == "playlist":
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            raise FriendlyError("no_video", "No se encontró un video descargable en ese enlace.")
        info = entries[0]
    return info


async def analyze(url: str, adapter: PlatformAdapter, content_type: dict, *, use_cache: bool = True
                  ) -> AnalysisResult:
    canonical = adapter.canonical(url)
    token = make_token(canonical)
    if use_cache and (hit := cache.get(token)):
        return hit
    # Coalescencia: varias peticiones simultáneas del mismo enlace comparten una sola extracción.
    fut = cache._inflight.get(token)
    if fut is None:
        loop = asyncio.get_running_loop()
        allow_private = get_settings().enable_test_adapter and adapter.key == "testsource"
        fut = loop.run_in_executor(_executor, _extract, url, adapter, allow_private)
        cache._inflight[token] = fut
        try:
            info = await asyncio.wait_for(asyncio.shield(fut), timeout=90)
        except asyncio.TimeoutError:
            raise FriendlyError("timeout", "La plataforma tardó demasiado en responder.", 504)
        finally:
            cache._inflight.pop(token, None)
    else:
        info = await fut

    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming"):
        raise FriendlyError("live", "Las transmisiones en vivo o programadas no se pueden descargar.")
    raw_formats = info.get("formats") or []
    if raw_formats and all(f.get("has_drm") for f in raw_formats):
        raise FriendlyError("drm", "Este contenido está protegido con DRM y no se puede descargar.")
    options = build_options(info, adapter)
    if not options:
        raise FriendlyError("no_formats", "La plataforma no ofrece formatos descargables para este contenido.")

    result = AnalysisResult(
        token=token, platform=adapter.key, content_type=content_type, url=url, canonical_url=canonical,
        webpage_url=info.get("webpage_url") or url, video_id=info.get("id"), title=info.get("title"),
        uploader=info.get("uploader") or info.get("channel") or info.get("uploader_id"),
        duration=info.get("duration"), thumbnail=info.get("thumbnail"),
        width=info.get("width"), height=info.get("height"), options=options)
    cache.put(result)
    return result
