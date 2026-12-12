# App de escritorio para Windows

La app es **la misma plataforma** (detector de enlaces, opciones reales, cola, FFmpeg, historial) ejecutándose
en el equipo del usuario. Los videos se descargan **con la conexión del propio usuario**, como cuando los ve
en su navegador; no se usa ningún método para ocultarse ni para evadir restricciones de las plataformas.

## Cómo funciona

```
VideoDownloaderPro.exe
 ├─ app/desktop/launcher.py   puerto libre en 127.0.0.1 + token secreto por arranque
 ├─ servidor FastAPI          misma API que la web (modo VDP_DESKTOP)
 ├─ ventana nativa            pywebview (WebView2 de Windows); si falta, abre el navegador
 └─ bin/                      ffmpeg.exe, ffprobe.exe (LGPL) y deno.exe
```

- **Seguridad del servidor local:** solo escucha en `127.0.0.1`; exige el `Host` exacto (evita DNS
  rebinding), rechaza peticiones con `Origin` ajeno y pide la cookie de sesión con el token generado en cada
  arranque. Una web maliciosa abierta en el navegador no puede usar la app. El panel `/admin` no existe en
  la app. La protección SSRF es la misma que en la web.
- **Archivos:** al terminar, cada descarga se copia a `Descargas\Video Downloader Pro` (nombres saneados
  para Windows y sin sobrescribir). Los temporales se borran solos.
- **Datos de la app:** `%LOCALAPPDATA%\VideoDownloaderPro` (base de datos, licencia, registros).

## Premium en la app

1. El usuario compra Premium **en la web** (PayPal o tarjeta); al pagar recibe su código `VDP-XXXX-XXXX-XXXX`.
2. En la app → Premium → escribe el código. La app llama a la web:
   - `POST /api/license/activate` `{device_id, code}` → valida el código; cada instalación cuenta como un
     dispositivo (máximo 3 por suscripción, igual que los navegadores).
   - `POST /api/license/status` `{device_id}` → cada 6 horas; si la suscripción se cancela o falla el
     cobro, la app vuelve al plan gratuito.
   - `POST /api/license/deactivate` → libera el puesto.
3. Sin internet se conserva el último estado durante **7 días**.

El `device_id` es un secreto aleatorio guardado en el equipo. Como en cualquier programa instalado, alguien
con conocimientos técnicos podría alterar las comprobaciones locales; el cobro siempre ocurre en la web.

## Compilar el instalador

Lo hace GitHub Actions (`.github/workflows/desktop-windows.yml`) en una máquina Windows:

1. En GitHub → *Settings → Secrets and variables → Actions → Variables*, crea **`VDP_SITE_URL`** con la
   dirección `https://` de tu web (p. ej. `https://tu-app.onrender.com`). La app valida ahí los códigos.
2. Cada envío a `main` (o a ramas `claude/**`) que toque el código compila la app, ejecuta la **autoprueba
   del programa compilado** (página, API, bloqueo sin token, FFmpeg incluido y codificador MP3) y genera
   `VideoDownloaderPro-Setup-X.Y.Z.exe` como artefacto descargable en la pestaña *Actions*.
3. Para publicar una versión: crea una etiqueta `v1.0.0` (*Releases → Draft a new release*). El instalador
   se adjunta a la *Release* de GitHub.
4. En la web configura `VDP_DESKTOP_LATEST_VERSION=1.0.0` y `VDP_DESKTOP_DOWNLOAD_URL=<enlace al .exe de la
   Release>`. La página `/descargar-app` muestra el botón y las apps antiguas avisan de la actualización.
5. Cada lunes se recompila con la última versión de yt-dlp (las plataformas cambian a menudo): publica una
   nueva etiqueta cuando quieras distribuirla.

Compilación local en Windows (opcional):

```powershell
pip install -r desktop/requirements-desktop.txt
# copia ffmpeg.exe, ffprobe.exe y deno.exe en desktop\bin
python desktop/write_config.py
pyinstaller --noconfirm --clean desktop/vdp.spec
dist\VideoDownloaderPro\VideoDownloaderPro.exe --self-test
```

## Avisos

- **SmartScreen:** sin certificado de firma de código, Windows muestra “Windows protegió su PC” la primera
  vez (*Más información → Ejecutar de todas formas*). Un certificado (≈100–300 USD/año) lo evita con el tiempo.
- **Tiendas:** Microsoft Store, Google Play y App Store no admiten descargadores de YouTube; distribúyela desde
  tu web.
- **Licencias:** FFmpeg se incluye en su compilación **LGPL** (su licencia va en `bin\FFMPEG-LICENSE.txt`);
  yt-dlp es Unlicense y Deno MIT.
- **WebView2:** viene con Windows 10/11 actualizados; si falta, la app se abre en el navegador.
