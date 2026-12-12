"""Procesador de archivos: operaciones FFmpeg permitidas (quitar audio) y validación del archivo final.

FFmpeg se invoca siempre con una lista de argumentos (sin shell), sobre archivos locales
ya descargados, por lo que no es posible inyectar comandos.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

# En la app de Windows (sin consola) evita que cada llamada a FFmpeg abra una ventana negra.
_NO_WINDOW = {"creationflags": 0x08000000} if sys.platform == "win32" else {}

ALLOWED_EXTENSIONS = {"mp4", "webm", "mkv", "mov", "m4a", "mp3", "ogg", "opus", "aac"}
MIME = {"mp4": "video/mp4", "webm": "video/webm", "mkv": "video/x-matroska", "mov": "video/quicktime",
        "m4a": "audio/mp4", "mp3": "audio/mpeg", "ogg": "audio/ogg", "opus": "audio/ogg", "aac": "audio/aac"}


class FileProcessingError(RuntimeError):
    pass


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def strip_audio(src: Path, timeout: int) -> Path:
    dst = src.with_name(src.stem + " (sin audio)" + src.suffix)
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
           "-map", "0:v:0", "-c", "copy", "-an", str(dst)]
    proc = subprocess.run(cmd, capture_output=True, timeout=timeout, **_NO_WINDOW)
    if proc.returncode != 0 or not dst.exists():
        raise FileProcessingError("FFmpeg no pudo quitar el audio: " + proc.stderr.decode(errors="ignore")[-500:])
    src.unlink(missing_ok=True)
    return dst


def probe(path: Path) -> dict:
    cmd = ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)]
    proc = subprocess.run(cmd, capture_output=True, timeout=60, **_NO_WINDOW)
    if proc.returncode != 0:
        raise FileProcessingError("El archivo descargado no es un medio válido.")
    data = json.loads(proc.stdout or b"{}")
    streams = data.get("streams", [])
    return {
        "has_video": any(s.get("codec_type") == "video" and s.get("disposition", {}).get("attached_pic") != 1
                         for s in streams),
        "has_audio": any(s.get("codec_type") == "audio" for s in streams),
        "duration": float(data.get("format", {}).get("duration") or 0) or None,
    }


def validate_output(path: Path, expect_video: bool) -> dict:
    ext = path.suffix.lower().lstrip(".")
    if ext not in ALLOWED_EXTENSIONS:
        raise FileProcessingError(f"Tipo de archivo no permitido: .{ext}")
    info = probe(path)
    if expect_video and not info["has_video"]:
        raise FileProcessingError("El archivo resultante no contiene video.")
    if not expect_video and not info["has_audio"]:
        raise FileProcessingError("El archivo resultante no contiene audio.")
    return info
