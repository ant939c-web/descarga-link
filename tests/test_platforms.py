"""Detector de plataformas y clasificación del tipo de contenido (sin red)."""
import pytest
import yt_dlp

from app.platforms.registry import ADAPTERS, UnsupportedPlatform, detect

CASES = [
    ("https://www.tiktok.com/@user/video/7300000000000000000", "tiktok", "video"),
    ("https://vm.tiktok.com/ZMabc123/", "tiktok", "video"),
    ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "youtube", "video"),
    ("https://youtu.be/dQw4w9WgXcQ", "youtube", "video"),
    ("https://youtube.com/shorts/abcdefghijk", "youtube", "short"),
    ("https://m.youtube.com/watch?v=dQw4w9WgXcQ", "youtube", "video"),
    ("https://www.facebook.com/watch/?v=1234567890", "facebook", "video"),
    ("https://www.facebook.com/reel/1234567890", "facebook", "reel"),
    ("https://fb.watch/abcDEF/", "facebook", "video"),
    ("https://www.facebook.com/user/posts/123", "facebook", "post"),
    ("https://www.instagram.com/reel/Cabc123/", "instagram", "reel"),
    ("https://www.instagram.com/p/Cabc123/", "instagram", "post"),
    ("https://x.com/user/status/1234567890", "x", "post"),
    ("https://twitter.com/user/status/1234567890", "x", "post"),
    ("https://vimeo.com/76979871", "vimeo", "video"),
    ("https://www.dailymotion.com/video/x7tgad0", "dailymotion", "video"),
    ("https://www.reddit.com/r/videos/comments/abc/title/", "reddit", "post"),
    ("https://www.pinterest.com/pin/123456/", "pinterest", "post"),
    ("https://pin.it/abc", "pinterest", "video"),
    ("https://clips.twitch.tv/SomeClip", "twitch", "clip"),
    ("https://www.twitch.tv/videos/123456", "twitch", "vod"),
]


@pytest.mark.parametrize("url,key,ctype", CASES)
def test_detect(url, key, ctype):
    adapter = detect(url)
    assert adapter.key == key
    assert adapter.classify(url).key == ctype


@pytest.mark.parametrize("url", ["https://example.com/video.mp4", "https://notyoutube.com/watch?v=1",
                                 "https://youtube.com.evil.com/watch?v=1"])
def test_unsupported(url):
    with pytest.raises(UnsupportedPlatform):
        detect(url)


def test_canonical_removes_tracking():
    yt = detect("https://youtube.com/")
    assert yt.canonical("https://www.youtube.com/watch?v=abc&si=track&feature=share") == \
        yt.canonical("https://m.youtube.com/watch?v=abc")


def test_extractor_names_exist():
    """Cada adaptador debe referirse a extractores yt-dlp que existen de verdad."""
    for a in ADAPTERS:
        ydl = yt_dlp.YoutubeDL({"allowed_extractors": list(a.extractors), "quiet": True})
        assert len(ydl._ies) >= len(a.extractors), (a.key, list(ydl._ies))


@pytest.mark.parametrize("url,key", [(u, k) for u, k, _ in CASES])
def test_ytdlp_extractor_accepts_url(url, key):
    """El extractor permitido del adaptador reconoce el formato de enlace (sin red).
    Los enlaces cortos se expanden antes (siguiendo redirecciones), por eso se omiten aquí."""
    from urllib.parse import urlsplit
    a = detect(url)
    if a.is_short_link(urlsplit(url).hostname):
        return
    ydl = yt_dlp.YoutubeDL({"allowed_extractors": list(a.extractors), "quiet": True})
    assert any(ie.suitable(url) for ie in ydl._ies.values()), url
