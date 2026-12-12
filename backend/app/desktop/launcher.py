"""Lanzador de la app de escritorio de Video Downloader Pro.

1. Prepara las carpetas del usuario (%LOCALAPPDATA%\\VideoDownloaderPro en Windows).
2. Elige un puerto libre en 127.0.0.1 y genera un token secreto de sesión.
3. Inicia el servidor (la misma plataforma que la web) en un hilo.
4. Abre una ventana nativa (pywebview / WebView2) o, si no está disponible, el navegador.

Los videos se descargan con la conexión del propio usuario, como cuando los ve en su navegador.
"""
from __future__ import annotations

import json
import os
import secrets
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

APP_NAME = "Video Downloader Pro"
DEFAULT_SERVER = "https://video-downloader-pro.onrender.com"


def resource_dir() -> Path:
    """Carpeta con los recursos empaquetados (PyInstaller) o la raíz del repositorio en desarrollo."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parents[3]


def user_data_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "VideoDownloaderPro"


def _build_config() -> dict:
    """desktop_config.json se genera al compilar (URL de la web y versión)."""
    try:
        return json.loads((resource_dir() / "desktop_config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def say(msg: str) -> None:
    """El ejecutable de Windows no tiene consola (sys.stdout es None)."""
    if sys.stdout is not None:
        try:
            print(msg, flush=True)
        except OSError:
            pass


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def configure_environment(port: int, token: str) -> Path:
    data = user_data_dir()
    res = resource_dir()
    cfg = _build_config()
    bin_dir = res / "bin"  # ffmpeg.exe, ffprobe.exe y deno.exe incluidos en el instalador
    if bin_dir.is_dir():
        os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")
    secret_file = data / "secret.key"
    data.mkdir(parents=True, exist_ok=True)
    if not secret_file.exists():
        secret_file.write_text(secrets.token_urlsafe(48), encoding="utf-8")
    env = {
        "VDP_ENVIRONMENT": "production",
        "VDP_DESKTOP": "true",
        "VDP_DESKTOP_TOKEN": token,
        "VDP_DESKTOP_PORT": str(port),
        "VDP_SECRET_KEY": secret_file.read_text(encoding="utf-8").strip(),
        "VDP_ADMIN_PASSWORD": "",
        "VDP_DATA_DIR": str(data),
        "VDP_DATABASE_URL": f"sqlite:///{(data / 'app.db').as_posix()}",
        "VDP_DOWNLOADS_DIR": str(data / "temp"),
        "VDP_LOG_FILE": str(data / "logs" / "app.log"),
        "VDP_FRONTEND_DIR": str(res / "frontend"),
        "VDP_LICENSE_SERVER": os.environ.get("VDP_LICENSE_SERVER") or cfg.get("server") or DEFAULT_SERVER,
        "VDP_APP_VERSION": cfg.get("version") or "1.0.0",
        "VDP_MAX_CONCURRENT_JOBS": "2",
        "VDP_FILE_TTL_MINUTES": "180",
        "VDP_STORAGE_QUOTA_MB": "8192",
        "VDP_COOKIE_SECURE": "false",
        "VDP_TRUST_PROXY_HEADERS": "false",
        "VDP_ENABLE_TEST_ADAPTER": "false",
    }
    os.environ.update(env)
    return data


def start_server(port: int) -> threading.Thread:
    import uvicorn
    from app.main import app  # se importa después de fijar el entorno

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False,
                            proxy_headers=False, timeout_keep_alive=30, log_config=None, use_colors=False)
    server = uvicorn.Server(config)
    t = threading.Thread(target=server.run, name="vdp-server", daemon=True)
    t.start()
    return t


def wait_ready(port: int, timeout: float = 30) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2):
                return True
        except OSError:
            # /api/health exige la sesión (403) pero que responda ya indica que está listo
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=1):
                    return True
            except OSError:
                time.sleep(0.2)
    return False


def open_window(url: str) -> None:
    try:
        import webview  # pywebview: usa WebView2 (Edge) en Windows
    except ImportError:
        webview = None
    if webview is not None and not os.environ.get("VDP_USE_BROWSER"):
        try:
            webview.create_window(APP_NAME, url, width=1180, height=820, min_size=(380, 600),
                                  background_color="#0b1020", text_select=True)
            webview.start(private_mode=False, storage_path=str(user_data_dir() / "webview"))
            return
        except Exception as e:  # noqa: BLE001 - p. ej. falta WebView2: se usa el navegador
            _log(f"No se pudo abrir la ventana nativa ({e}); se usa el navegador.")
    webbrowser.open(url)
    say(f"{APP_NAME} está abierto en tu navegador. Cierra esta ventana para salir.")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        return


def _log(msg: str) -> None:
    try:
        log = user_data_dir() / "logs" / "launcher.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except OSError:
        pass


def self_test(port: int, url: str) -> int:
    """Abre la sesión como la ventana real y comprueba la API, FFmpeg y que la web pública esté bloqueada."""
    import http.cookiejar
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    with opener.open(url, timeout=15) as r:
        page_ok = r.status == 200 and b"Video Downloader" in r.read()
    with opener.open(f"http://127.0.0.1:{port}/api/health", timeout=15) as r:
        health = json.loads(r.read())
    with opener.open(f"http://127.0.0.1:{port}/api/platforms", timeout=15) as r:
        platforms = [p["key"] for p in json.loads(r.read())["platforms"]]
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/api/me", timeout=10)
        locked = False
    except urllib.error.HTTPError as e:
        locked = e.code == 403
    import subprocess
    try:
        enc = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, timeout=30,
                             **({"creationflags": 0x08000000} if sys.platform == "win32" else {})).stdout.decode()
    except OSError:
        enc = ""
    import yt_dlp
    result = {"page": page_ok, "health": health, "platforms": platforms, "locked_without_token": locked,
              "frozen": bool(getattr(sys, "frozen", False)), "mp3_encoder": "libmp3lame" in enc,
              "yt_dlp": yt_dlp.version.__version__, "version": os.environ.get("VDP_APP_VERSION")}
    import shutil
    ffmpeg_path = shutil.which("ffmpeg") or ""
    bundled = (resource_dir() / "bin").is_dir()
    result["ffmpeg_path"] = ffmpeg_path
    # en la app empaquetada debe usarse el FFmpeg incluido, no uno instalado en el equipo
    ffmpeg_ok = not bundled or Path(ffmpeg_path).resolve().parent == (resource_dir() / "bin").resolve()
    result["ffmpeg_bundled"] = bundled and ffmpeg_ok
    ok = bool(page_ok and health.get("ffmpeg") and locked and platforms and result["mp3_encoder"] and ffmpeg_ok)
    result["ok"] = ok
    (user_data_dir() / "selftest.json").write_text(json.dumps(result), encoding="utf-8")
    say(json.dumps(result))
    return 0 if ok else 1


def _ensure_streams() -> None:
    """El .exe de Windows sin consola tiene sys.stdout/sys.stderr = None y muchas librerías (uvicorn,
    logging) fallan al escribir en ellos. Se redirigen a un archivo de registro."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        log = user_data_dir() / "logs" / "console.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        stream = open(log, "a", encoding="utf-8", buffering=1)  # noqa: SIM115 - vive toda la ejecución
    except OSError:
        stream = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


def _watchdog(seconds: int) -> None:
    """En la autoprueba nunca debe quedarse colgado: termina el proceso si tarda demasiado."""
    def kill():
        time.sleep(seconds)
        _log(f"Autoprueba: tiempo agotado ({seconds} s)")
        os._exit(3)
    threading.Thread(target=kill, daemon=True).start()


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    _ensure_streams()
    try:
        return _main(argv)
    except Exception:  # noqa: BLE001 - sin esto PyInstaller muestra un cuadro de error modal
        import traceback
        _log("Error al iniciar:\n" + traceback.format_exc())
        return 1


def _main(argv: list[str]) -> int:
    if "--self-test" in argv:
        _watchdog(180)
    port = free_port()
    token = secrets.token_urlsafe(32)
    configure_environment(port, token)
    sys.path.insert(0, str(resource_dir() / "backend"))
    start_server(port)
    if not wait_ready(port):
        _log("No se pudo iniciar el servidor local.")
        return 1
    url = f"http://127.0.0.1:{port}/desktop/start?t={token}"
    if "--self-test" in argv:  # verificación automática de la compilación (CI)
        return self_test(port, url)
    open_window(url)
    return 0


if __name__ == "__main__":
    sys.exit(main())
