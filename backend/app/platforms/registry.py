"""Registro de adaptadores y detector de plataformas."""
from __future__ import annotations

from urllib.parse import urlsplit

from ..core.config import get_settings
from .base import ContentType, PlatformAdapter

SHORT = ContentType("short", "YouTube Short")
REEL = ContentType("reel", "Reel")
POST = ContentType("post", "Publicación")
CLIP = ContentType("clip", "Clip")
VOD = ContentType("vod", "VOD")
VIDEO = ContentType("video", "Video")

ADAPTERS: list[PlatformAdapter] = [
    PlatformAdapter(
        key="youtube", name="YouTube", color="#ff0033",
        domains=("youtube.com", "youtu.be", "youtube-nocookie.com"),
        extractors=("youtube",),
        content_patterns=((r"/shorts/", SHORT),),
        keep_query=("v",),
        notes="Los Términos de YouTube solo permiten descargar donde YouTube lo habilita explícitamente "
              "o con permiso del titular. Úsalo con contenido propio o con licencia (p. ej. Creative Commons).",
    ),
    PlatformAdapter(
        key="tiktok", name="TikTok", color="#25f4ee",
        domains=("tiktok.com",),
        extractors=("TikTok", "vm.tiktok"),
        notes="Solo videos públicos. Respeta la opción del creador de deshabilitar descargas.",
    ),
    PlatformAdapter(
        key="facebook", name="Facebook", color="#1877f2",
        domains=("facebook.com", "fb.watch", "fb.com"),
        extractors=("facebook", "facebook:reel", "FacebookRedirectURL", "FacebookPluginsVideo"),
        content_patterns=((r"/reel/", REEL), (r"/watch", VIDEO), (r"/posts?/|/permalink", POST)),
        keep_query=("v",), short_domains=("fb.watch",),
        notes="Solo videos públicos sin inicio de sesión. Contenido de grupos privados o perfiles "
              "restringidos no está disponible.",
    ),
    PlatformAdapter(
        key="instagram", name="Instagram", color="#e1306c",
        domains=("instagram.com", "instagr.am"),
        extractors=("Instagram",), short_domains=("instagr.am",),
        content_patterns=((r"/reels?/", REEL), (r"/p/", POST), (r"/tv/", VIDEO)),
        notes="Instagram exige inicio de sesión para gran parte del contenido; esta plataforma no lo usa, "
              "por lo que solo funcionan publicaciones públicas que Instagram sirva de forma anónima.",
    ),
    PlatformAdapter(
        key="x", name="X (Twitter)", color="#e7e9ea",
        domains=("x.com", "twitter.com", "t.co"),
        extractors=("twitter", "twitter:card", "twitter:shortener", "twitter:amplify"),
        content_patterns=((r"/status/", POST),),
        notes="Solo publicaciones públicas.",
    ),
    PlatformAdapter(
        key="vimeo", name="Vimeo", color="#1ab7ea",
        domains=("vimeo.com", "player.vimeo.com"),
        extractors=("vimeo",),
        notes="Videos protegidos con contraseña o de pago no están soportados.",
    ),
    PlatformAdapter(
        key="dailymotion", name="Dailymotion", color="#0a7cff",
        domains=("dailymotion.com", "dai.ly"),
        extractors=("dailymotion",),
    ),
    PlatformAdapter(
        key="reddit", name="Reddit", color="#ff4500",
        domains=("reddit.com", "redd.it", "v.redd.it"),
        extractors=("Reddit",), short_domains=("redd.it", "v.redd.it"),
        content_patterns=((r"/comments/", POST),),
    ),
    PlatformAdapter(
        key="pinterest", name="Pinterest", color="#e60023",
        domains=("pinterest.com", "pin.it") + tuple(f"pinterest.{t}" for t in
                                                    ("es", "com.mx", "co.uk", "fr", "de", "ca", "it", "jp")),
        extractors=("Pinterest",), short_domains=("pin.it",),
        content_patterns=((r"/pin/", POST),),
    ),
    PlatformAdapter(
        key="twitch", name="Twitch", color="#9146ff",
        domains=("twitch.tv", "clips.twitch.tv"),
        extractors=("twitch:clips", "twitch:vod"),
        content_patterns=((r"clips\.twitch\.tv|/clip/", CLIP), (r"/videos/", VOD)),
        default_enabled=False,
        notes="Deshabilitado por defecto. Habilítalo solo para clips/VODs que el titular permita descargar "
              "(p. ej. tu propio canal). Las transmisiones en vivo no se admiten.",
    ),
]

# Adaptador exclusivo de pruebas automatizadas (sirve archivos de un servidor HTTP local).
TEST_ADAPTER = PlatformAdapter(
    key="testsource", name="Fuente de pruebas", color="#94a3b8",
    domains=("127.0.0.1",), extractors=("generic",),
    notes="Solo para pruebas automatizadas.",
)


class UnsupportedPlatform(ValueError):
    pass


def all_adapters() -> list[PlatformAdapter]:
    items = list(ADAPTERS)
    if get_settings().enable_test_adapter:
        items.append(TEST_ADAPTER)
    return items


def get_adapter(key: str) -> PlatformAdapter | None:
    return next((a for a in all_adapters() if a.key == key), None)


def detect(url: str) -> PlatformAdapter:
    host = (urlsplit(url).hostname or "").lower()
    for adapter in all_adapters():
        if adapter.matches_host(host):
            return adapter
    raise UnsupportedPlatform("Esta plataforma no está soportada todavía.")


def adapter_state(adapter: PlatformAdapter, adapters_cfg: dict) -> dict:
    cfg = adapters_cfg.get(adapter.key, {})
    return {"enabled": cfg.get("enabled", adapter.default_enabled), "verified": cfg.get("verified", False),
            "verified_at": cfg.get("verified_at")}
