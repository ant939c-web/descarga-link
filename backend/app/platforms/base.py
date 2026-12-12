"""Contrato común de los adaptadores de plataforma."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlsplit, urlunsplit


@dataclass(frozen=True)
class ContentType:
    key: str     # video | short | reel | post | clip | vod
    label: str


@dataclass
class PlatformAdapter:
    key: str
    name: str
    domains: tuple[str, ...]
    extractors: tuple[str, ...]          # nombres exactos de extractores yt-dlp permitidos
    content_patterns: tuple[tuple[str, ContentType], ...] = ()
    default_content: ContentType = ContentType("video", "Video")
    color: str = "#6366f1"
    allow_audio_extraction: bool = True
    default_enabled: bool = True
    notes: str = ""
    # parámetros de consulta relevantes que se conservan al canonicalizar
    keep_query: tuple[str, ...] = ()
    # dominios de enlaces cortos que se resuelven (siguiendo redirecciones de forma segura) antes de extraer
    short_domains: tuple[str, ...] = ()
    extra_ydl_opts: dict = field(default_factory=dict)

    def matches_host(self, host: str) -> bool:
        host = host.lower()
        return any(host == d or host.endswith("." + d) for d in self.domains)

    def is_short_link(self, host: str) -> bool:
        host = host.lower()
        return any(host == d or host.endswith("." + d) for d in self.short_domains)

    def classify(self, url: str) -> ContentType:
        for pattern, ctype in self.content_patterns:
            if re.search(pattern, url, re.I):
                return ctype
        return self.default_content

    def canonical(self, url: str) -> str:
        """URL sin parámetros de rastreo, usada para detectar duplicados."""
        p = urlsplit(url)
        q = parse_qs(p.query)
        kept = "&".join(f"{k}={q[k][0]}" for k in self.keep_query if k in q)
        host = p.hostname or ""
        for pre in ("www.", "m.", "mobile.", "web."):
            if host.startswith(pre):
                host = host[len(pre):]
        return urlunsplit(("https", host, p.path.rstrip("/"), kept, ""))

    def public_info(self) -> dict:
        return {"key": self.key, "name": self.name, "color": self.color, "domains": list(self.domains),
                "allow_audio_extraction": self.allow_audio_extraction, "notes": self.notes}
