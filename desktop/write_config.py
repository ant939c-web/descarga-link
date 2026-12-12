"""Escribe desktop/desktop_config.json (web de licencias y versión) antes de compilar."""
import json
import os
from pathlib import Path

server = os.environ.get("VDP_SITE_URL", "").strip().rstrip("/") or "https://video-downloader-pro.onrender.com"
if not server.startswith("https://"):
    raise SystemExit("VDP_SITE_URL debe empezar por https://")
cfg = {"server": server, "version": os.environ.get("VDP_VERSION", "1.0.0")}
Path(__file__).with_name("desktop_config.json").write_text(json.dumps(cfg), encoding="utf-8")
print(cfg)
