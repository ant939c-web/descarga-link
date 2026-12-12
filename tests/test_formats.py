"""Construcción de opciones de descarga a partir de la lista de formatos de yt-dlp.

Los diccionarios usan la estructura documentada de yt-dlp (campos format_id, vcodec, acodec, height,
filesize...). No representan respuestas reales de ninguna plataforma; prueban la lógica de selección.
"""
from app.platforms.registry import detect
from app.services.metadata import build_options

YT = detect("https://youtube.com/")


def fmt(fid, ext, h=None, w=None, v="avc1", a="none", size=None, tbr=None, **kw):
    return {"format_id": fid, "ext": ext, "height": h, "width": w, "vcodec": v, "acodec": a, "filesize": size,
            "tbr": tbr, "url": "https://x/" + fid, **kw}


def test_dash_style_merges_and_offers_noaudio():
    info = {"duration": 100, "formats": [
        fmt("140", "m4a", v="none", a="mp4a.40.2", size=1_600_000, abr=128),
        fmt("251", "webm", v="none", a="opus", size=1_500_000, abr=130),
        fmt("134", "mp4", 360, 640, size=3_000_000), fmt("135", "mp4", 480, 854, size=5_000_000),
        fmt("136", "mp4", 720, 1280, size=9_000_000), fmt("137", "mp4", 1080, 1920, size=20_000_000),
        fmt("248", "webm", 1080, 1920, v="vp9", size=15_000_000),
        fmt("18", "mp4", 360, 640, a="mp4a.40.2", size=4_000_000),
        fmt("sb0", "mhtml", 45, 80, v="none", a="none", format_note="storyboard"),
    ]}
    opts = {o.id: o for o in build_options(info, YT)}
    assert set(opts) == {"v1080", "n1080", "v720", "n720", "v480", "n480", "v360", "n360", "mp3", "m4a"}
    assert opts["v1080"].format_spec == "137+140" and opts["v1080"].ext == "mp4" and opts["v1080"].original
    assert opts["v1080"].size_bytes == 21_600_000
    assert opts["v360"].format_spec == "18" and not opts["v360"].requires_merge  # progresivo preferido
    assert opts["n720"].format_spec == "136" and not opts["n720"].has_audio
    assert opts["mp3"].size_bytes == 192_000 // 8 * 100


def test_no_invented_resolutions():
    info = {"duration": 10, "formats": [fmt("a", "mp4", 540, 960, a="aac", size=1000)]}
    ids = [o.id for o in build_options(info, YT)]
    assert ids == ["v540", "n540", "mp3"]  # solo lo que existe; la versión sin audio requiere FFmpeg
    o = build_options(info, YT)[1]
    assert o.strip_audio


def test_unknown_size_stays_unknown():
    info = {"formats": [fmt("a", "mp4", 720, 1280, a="aac")]}
    assert build_options(info, YT)[0].size_bytes is None


def test_vertical_video_uses_short_side():
    info = {"duration": 5, "formats": [fmt("h264_1080", "mp4", 1920, 1080, a="aac", size=5000)]}
    o = build_options(info, YT)[0]
    assert o.label == "1080p Full HD" and o.height == 1920


def test_drm_formats_excluded():
    info = {"formats": [fmt("d", "mp4", 720, 1280, a="aac", has_drm=True)]}
    assert build_options(info, YT) == []


def test_audio_only_source():
    info = {"duration": 60, "formats": [fmt("aud", "m4a", v="none", a="mp4a", size=900_000, abr=120)]}
    assert [o.id for o in build_options(info, YT)] == ["mp3", "m4a"]


def test_audio_extraction_disabled_adapter():
    import dataclasses
    no_audio = dataclasses.replace(YT, allow_audio_extraction=False)
    info = {"duration": 60, "formats": [fmt("a", "mp4", 720, 1280, a="aac", size=1)]}
    assert all(o.kind != "audio" for o in build_options(info, no_audio))
