#!/usr/bin/env python3
"""Verificación REAL de plataformas desde el servidor de producción.

Para cada plataforma analiza un enlace público y descarga la opción de video más pequeña.
Solo si ambos pasos funcionan, la plataforma queda marcada como "verificada" en la base de datos
(la misma que usa la aplicación). Úsalo con enlaces de contenido que tengas derecho a descargar.

Uso:
  python scripts/verify_platforms.py tiktok=https://www.tiktok.com/@x/video/123 youtube=https://youtu.be/...
  python scripts/verify_platforms.py --file enlaces.txt      # líneas "plataforma=url"
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.api.admin import run_verification  # noqa: E402
from app.core.db import init_engine  # noqa: E402
from app.core.urlguard import install_egress_guard  # noqa: E402
from app.services.errors import setup_logging  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pairs", nargs="*", help="plataforma=url")
    ap.add_argument("--file")
    args = ap.parse_args()
    pairs = list(args.pairs)
    if args.file:
        pairs += [line.strip() for line in Path(args.file).read_text().splitlines()
                  if line.strip() and not line.startswith("#")]
    if not pairs:
        ap.error("indica al menos un par plataforma=url")
    setup_logging()
    init_engine()
    install_egress_guard()
    ok_all = True
    for pair in pairs:
        key, _, url = pair.partition("=")
        report = asyncio.run(run_verification(key.strip(), url.strip()))
        ok_all &= report["verified"]
        status = "VERIFICADA" if report["verified"] else "FALLÓ"
        print(f"[{status}] {key}: {url}")
        print(json.dumps(report["steps"], ensure_ascii=False, indent=2))
    sys.exit(0 if ok_all else 1)


if __name__ == "__main__":
    main()
