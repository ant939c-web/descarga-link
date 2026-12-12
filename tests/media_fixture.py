"""Genera medios de prueba reales con FFmpeg y los sirve por HTTP local.

Estructura HLS:
  master.m3u8
    - 360p combinado (video+audio)
    - 720p solo video + grupo de audio separado  -> obliga a fusionar con FFmpeg
"""
from __future__ import annotations

import functools
import http.server
import subprocess
import threading
from pathlib import Path


def _run(args):
    subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def build_media(root: Path, seconds: int = 4) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    if (root / "master.m3u8").exists():
        return root
    src_v = ["-f", "lavfi", "-i", f"testsrc2=size=1280x720:rate=25:duration={seconds}"]
    src_a = ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}"]
    hls = ["-f", "hls", "-hls_time", "1", "-hls_playlist_type", "vod"]
    gop = ["-g", "25", "-keyint_min", "25", "-sc_threshold", "0"]
    (root / "v360").mkdir(exist_ok=True)
    (root / "v720").mkdir(exist_ok=True)
    (root / "aud").mkdir(exist_ok=True)
    _run([*src_v, *src_a, "-vf", "scale=640:360", "-c:v", "libx264", "-profile:v", "baseline", "-pix_fmt",
          "yuv420p", *gop, "-c:a", "aac", "-b:a", "96k", *hls, str(root / "v360" / "index.m3u8")])
    _run([*src_v, "-an", "-c:v", "libx264", "-profile:v", "main", "-pix_fmt", "yuv420p", *gop, *hls,
          str(root / "v720" / "index.m3u8")])
    _run([*src_a, "-vn", "-c:a", "aac", "-b:a", "128k", *hls, str(root / "aud" / "index.m3u8")])
    (root / "master.m3u8").write_text(
        "#EXTM3U\n#EXT-X-VERSION:3\n"
        '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="en",DEFAULT=YES,AUTOSELECT=YES,URI="aud/index.m3u8"\n'
        '#EXT-X-STREAM-INF:BANDWIDTH=900000,RESOLUTION=640x360,CODECS="avc1.42c01e,mp4a.40.2"\n'
        "v360/index.m3u8\n"
        '#EXT-X-STREAM-INF:BANDWIDTH=2500000,RESOLUTION=1280x720,CODECS="avc1.4d401f,mp4a.40.2",AUDIO="aud"\n'
        "v720/index.m3u8\n")
    # archivo "privado": devuelve 403
    return root


class _Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/private"):
            self.send_response(403)
            self.end_headers()
            self.wfile.write(b"Forbidden")
            return
        if self.path.startswith("/slow/"):  # simula una conexión lenta (cancelación / progreso)
            import os
            import time
            self.path = self.path[len("/slow"):]
            path = self.translate_path(self.path)
            if not path.endswith(".ts") or not os.path.isfile(path):
                time.sleep(0.3)
                return super().do_GET()
            data = open(path, "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                for i in range(0, len(data), 16384):
                    self.wfile.write(data[i:i + 16384])
                    self.wfile.flush()
                    time.sleep(0.03)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return None
        return super().do_GET()


def serve(root: Path) -> tuple[http.server.ThreadingHTTPServer, int]:
    handler = functools.partial(_Handler, directory=str(root))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, httpd.server_address[1]
