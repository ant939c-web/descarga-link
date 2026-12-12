# -*- mode: python ; coding: utf-8 -*-
# PyInstaller: app de escritorio de Video Downloader Pro (carpeta, no un único .exe: arranca más rápido
# y los antivirus la marcan menos). Uso: pyinstaller --noconfirm --clean desktop/vdp.spec
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).parent
DESK = ROOT / "desktop"

datas = [(str(ROOT / "frontend"), "frontend")]
if (DESK / "desktop_config.json").exists():
    datas.append((str(DESK / "desktop_config.json"), "."))
if (DESK / "bin").is_dir():  # ffmpeg.exe, ffprobe.exe, deno.exe y sus licencias
    datas.append((str(DESK / "bin"), "bin"))

hiddenimports = (collect_submodules("app") + collect_submodules("uvicorn")
                 + ["sqlalchemy.dialects.sqlite", "webview"])

a = Analysis(
    [str(DESK / "entry.py")],
    pathex=[str(ROOT / "backend")],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "pytest", "IPython", "matplotlib"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="VideoDownloaderPro",
    console=False,
    icon=str(DESK / "icon.ico"),
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="VideoDownloaderPro", upx=False)
