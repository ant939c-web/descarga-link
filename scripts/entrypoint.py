#!/usr/bin/env python3
"""Arranque del contenedor.

- Si arranca como root (necesario en Render y otros servicios donde el disco persistente se monta como
  root), crea las carpetas de datos, se las asigna al usuario sin privilegios `vdp` y deja de ser root
  antes de iniciar la app. La app nunca se ejecuta como root.
- Usa el puerto de la variable PORT (Render la define; por defecto 8000).
"""
from __future__ import annotations

import os
import pwd
import sys

APP_USER = "vdp"


def _chown_tree(path: str, uid: int, gid: int) -> None:
    for root, dirs, files in os.walk(path):
        for name in [root, *(os.path.join(root, d) for d in dirs), *(os.path.join(root, f) for f in files)]:
            try:
                st = os.lstat(name)
                if st.st_uid != uid or st.st_gid != gid:
                    os.lchown(name, uid, gid)
            except OSError:
                pass


def main() -> None:
    data_dir = os.environ.get("VDP_DATA_DIR", "/app/data")
    if os.getuid() == 0:
        user = pwd.getpwnam(APP_USER)
        for sub in ("", "downloads", "logs"):
            os.makedirs(os.path.join(data_dir, sub), exist_ok=True)
        _chown_tree(data_dir, user.pw_uid, user.pw_gid)
        os.setgroups([])
        os.setgid(user.pw_gid)
        os.setuid(user.pw_uid)
        os.environ["HOME"] = user.pw_dir
    if os.getuid() == 0:
        sys.exit("No se pudo dejar de ser root; abortando por seguridad.")
    port = os.environ.get("PORT", "8000")
    if not port.isdigit():
        sys.exit("PORT inválido")
    args = ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", port,
            "--proxy-headers", "--forwarded-allow-ips", "*", "--timeout-keep-alive", "30"]
    os.execvp(args[0], args)


if __name__ == "__main__":
    main()
