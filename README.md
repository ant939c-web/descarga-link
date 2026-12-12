# Video Downloader Pro

Plataforma web para descargar videos **públicos** a partir de enlaces de redes sociales. Detecta la plataforma,
consulta los formatos que realmente existen, y descarga en segundo plano con progreso en vivo, cancelación,
reintentos, deduplicación y entrega por streaming (con reanudación por `Range`).

> **Uso responsable.** La herramienta solo procesa contenido público sin iniciar sesión, nunca pide
> contraseñas ni usa cookies de terceros, y rechaza contenido con DRM, privado, de pago o en vivo.
> Algunas plataformas (YouTube en particular) prohíben en sus términos descargar fuera de sus apps salvo
> permiso del titular: el operador del servicio decide qué adaptadores activar desde `/admin`.

## App de escritorio (Windows)

Además de la web, el proyecto genera una **app para Windows** que descarga con la conexión del propio
usuario (funciona mejor con plataformas que limitan las descargas desde servidores). Es la misma plataforma
empaquetada: guarda en *Descargas › Video Downloader Pro*, 2 anuncios en la versión gratuita y Premium con el
mismo código de acceso que se obtiene al pagar en la web. Se compila sola en GitHub Actions y la web la ofrece
en `/descargar-app`. Detalles en [docs/DESKTOP.md](docs/DESKTOP.md).

## Monetización

- **Premium: 5 USD/mes** con **PayPal** y/o **Paddle (pago directo con tarjeta)**: suscripción mensual
  automática; ambos aceptan vendedores de República Dominicana sin RNC y pueden estar activos a la vez
  (se muestran los dos botones). Stripe queda como alternativa opcional. Sin anuncios,
  resolución hasta 8K, prioridad en la cola y límites más altos. El usuario cancela desde la página
  Premium o desde PayPal y conserva el mes ya pagado.
- **Gratuito: 2 anuncios antes de cada descarga.** El servidor mide la duración de cada anuncio (15 s por
  defecto) y la descarga exige haberlos visto, ligada al mismo usuario, enlace y opción, y de un solo uso:
  no se puede saltar desde el navegador. Si no configuras anuncios externos se muestra un anuncio propio
  que promociona Premium.
- Como los usuarios son anónimos, al pagar se genera un **código de acceso** (`VDP-XXXX-XXXX-XXXX`) para
  activar Premium en otro navegador o tras borrar cookies (máximo 3 navegadores).
- Todo se ajusta en `/admin`: precio (variable de entorno), número de anuncios, segundos por anuncio,
  código HTML de cada anuncio, suscripciones e ingresos mensuales.

**Configurar PayPal (recomendado):**

1. Crea o convierte tu cuenta en **cuenta Business** en paypal.com (República Dominicana) y vincula tu banco
   para retirar (PayPal indica Banco Popular como opción en RD).
2. En <https://developer.paypal.com> → *Apps & Credentials*, crea una app en **Sandbox** y copia
   `VDP_PAYPAL_CLIENT_ID` y `VDP_PAYPAL_CLIENT_SECRET` (`VDP_PAYPAL_MODE=sandbox`).
3. Ejecuta `python scripts/paypal_setup.py` y copia el plan que muestra en `VDP_PAYPAL_PLAN_ID`.
4. En la app de PayPal agrega un webhook a `https://TU-DOMINIO/api/billing/paypal/webhook` con los eventos
   `BILLING.SUBSCRIPTION.*` y `PAYMENT.SALE.COMPLETED`; copia su ID en `VDP_PAYPAL_WEBHOOK_ID`.
5. Prueba una suscripción con una cuenta de comprador sandbox. Cuando funcione, repite los pasos 2–4 en
   modo **Live** (`VDP_PAYPAL_MODE=live`) para cobrar de verdad.

**Configurar Paddle (tarjeta directa, sin RNC):**

1. Regístrate en <https://vendors.paddle.com> eligiendo **Individual** (cédula o pasaporte + comprobante de
   domicilio). Paddle revisa tu sitio antes de aprobar: publica antes los Términos, la Privacidad, el precio
   y una política de reembolsos. Para probar mientras tanto usa <https://sandbox-vendors.paddle.com>.
2. *Developer tools → Authentication*: crea una **API key** (`VDP_PADDLE_API_KEY`) y un **client-side token**
   (`VDP_PADDLE_CLIENT_TOKEN`). Usa `VDP_PADDLE_ENVIRONMENT=sandbox` para pruebas.
3. Ejecuta `python scripts/paddle_setup.py` y copia el precio que muestra en `VDP_PADDLE_PRICE_ID`.
4. *Checkout → Checkout settings*: pon como *Default payment link* `https://TU-DOMINIO/pagar` y aprueba
   tu dominio.
5. *Developer tools → Notifications*: crea un destino `https://TU-DOMINIO/api/billing/paddle/webhook` con los
   eventos `subscription.*` y `transaction.completed`; copia su clave secreta en `VDP_PADDLE_WEBHOOK_SECRET`.
6. Prueba con la tarjeta de pruebas de Paddle (4242 4242 4242 4242, cualquier fecha futura, CVC 100). Cuando
   funcione, repite los pasos 2–5 en la cuenta real con `VDP_PADDLE_ENVIRONMENT=production`.

La página `/pagar` es la única que carga un script externo (Paddle.js), con una política CSP propia que solo
permite los dominios de Paddle. El formulario de tarjeta lo sirve Paddle; este servidor nunca ve tarjetas.

**Configurar Stripe (opcional, no disponible para cuentas de RD):** crea las claves en el panel de Stripe, define `VDP_STRIPE_SECRET_KEY`,
`VDP_PUBLIC_BASE_URL`, crea un webhook a `https://TU-DOMINIO/api/billing/webhook` con los eventos listados
en `.env.example` y copia su secreto en `VDP_STRIPE_WEBHOOK_SECRET`. Activa el portal de cliente en
*Settings → Billing → Customer portal*. Prueba primero con claves `sk_test_` y la tarjeta 4242 4242 4242 4242.

**Anuncios externos:** pega el código de tu red publicitaria en `/admin → Publicidad → Anuncio 1/2 antes
de cada descarga`. Se muestran en un iframe aislado; revisa que tu red permita ese formato (muchas,
como AdSense, tienen reglas sobre anuncios en ventanas o con temporizador: confírmalo con tu proveedor).

## Contenido

- [Arquitectura](#arquitectura)
- [Instalación local](#instalación-local)
- [Variables de entorno](#variables-de-entorno)
- [Producción](#producción) → detalles en [docs/DEPLOY.md](docs/DEPLOY.md) (incluye Render con `render.yaml`)
- [API](docs/API.md)
- [Pruebas](#pruebas)
- [Estado de las plataformas](#estado-de-las-plataformas)

## Arquitectura

```
frontend/                  HTML + CSS + JS (módulos ES, sin compilación)
  index.html, js/app.js      inicio, resultados, descargas, historial, configuración
  admin.html, js/admin.js    panel administrativo
  privacy.html, terms.html   páginas legales (plantillas)
backend/app/
  main.py                    FastAPI: middleware de seguridad, manejo de errores, archivos estáticos
  core/config.py             configuración (variables VDP_*)
  core/db.py                 modelos SQLAlchemy: users, jobs, error_logs, settings, ip_blocks, analyze_logs
  core/urlguard.py           validación de URL + protección SSRF (DNS y filtro de salida por hilo)
  core/security.py           límite de solicitudes, cookies firmadas, sesión admin, CSRF, bloqueos de IP
  platforms/base.py          contrato del adaptador
  platforms/registry.py      detector de plataformas + adaptadores (TikTok, YouTube, Facebook, ...)
  services/metadata.py       servicio de metadatos y construcción de opciones reales (yt-dlp)
  services/downloader.py     servicio de descarga (hooks de progreso, cancelación, límites)
  services/fileproc.py       procesador de archivos (FFmpeg sin shell, validación con ffprobe)
  services/jobs.py           administrador de trabajos: cola con prioridad, concurrencia, limpieza
  services/access.py         reglas de acceso: planes, cuotas, deduplicación, enlaces cortos
  services/settings_service.py  configuración editable en caliente (límites, planes, anuncios, adaptadores)
  services/errors.py         registro de errores (archivo rotativo + BD) y mensajes claros
  api/public.py, api/admin.py   rutas REST
tests/                     pruebas unitarias, de seguridad y de extremo a extremo con medios reales
scripts/verify_platforms.py  verificación real de plataformas desde el servidor
deploy/nginx.conf, Dockerfile, docker-compose.yml
```

**Flujo:** `POST /api/analyze` → validación + SSRF → detector → adaptador → yt-dlp extrae metadatos
(sin descargar) → se construyen las opciones a partir de los formatos reales → `POST /api/downloads`
crea un trabajo → la cola lo ejecuta en un hilo (yt-dlp + FFmpeg) → el cliente consulta el progreso →
`GET /api/downloads/{id}/file` transmite el archivo → la limpieza lo borra al vencer el TTL.

**Decisiones importantes**

- **yt-dlp como librería** (no por línea de comandos) y restringido con `allowed_extractors` al extractor
  de cada plataforma: un enlace de TikTok nunca puede activar el extractor genérico.
- **Sin credenciales:** `cookiefile`, `cookiesfrombrowser`, `username`, `password`, `usenetrc` desactivados;
  `allow_unplayable_formats=False` (nunca DRM); sin descargadores externos ni código remoto.
- **SSRF en dos capas:** la URL se valida y su DNS debe resolver a IP pública; además, mientras yt-dlp
  trabaja, `socket.getaddrinfo` se filtra en ese hilo para que redirecciones, CDNs o segmentos HLS
  tampoco puedan llegar a `127.0.0.1`, `10.0.0.0/8`, `169.254.169.254`, etc. (protege también contra
  DNS rebinding).
- **Nada inventado:** tamaño exacto si la plataforma lo da; si no, estimado a partir del bitrate real
  (marcado “≈”); si tampoco hay bitrate, “Tamaño desconocido”.
- **Streaming:** `FileResponse` envía el archivo por bloques y admite `Range` (descargas reanudables);
  nginx está configurado sin buffer para esas rutas.
- **Deduplicación:** el mismo enlace + la misma opción reutiliza el archivo ya procesado (incluso entre
  usuarios) mientras no expire, y una petición repetida devuelve el trabajo en curso.

## Instalación local

Requisitos: Python 3.11+, FFmpeg (`ffmpeg` y `ffprobe`). Recomendado: [Deno](https://deno.com) (yt-dlp
lo usa para algunos formatos de YouTube; si no está, intenta con Node.js).

```bash
python3 -m venv .venv
```

```bash
.venv/bin/pip install -r requirements-dev.txt
```

```bash
cp .env.example .env
```

Edita `.env` (para desarrollo basta con `VDP_ENVIRONMENT=development` y una `VDP_ADMIN_PASSWORD`), luego:

```bash
cd backend && ../.venv/bin/uvicorn app.main:app --reload --port 8000
```

Abre <http://localhost:8000> (la app) y <http://localhost:8000/admin> (el panel). La documentación
interactiva de la API está en <http://localhost:8000/api/docs>.

## Variables de entorno

| Variable | Por defecto | Descripción |
|---|---|---|
| `VDP_ENVIRONMENT` | `development` | `production` exige clave secreta fuerte y prohíbe el adaptador de pruebas |
| `VDP_SECRET_KEY` | — | **Obligatoria en producción** (≥ 32 caracteres). Firma cookies y tokens |
| `VDP_ADMIN_PASSWORD` | vacío | Contraseña del panel `/admin`; vacío = panel deshabilitado |
| `VDP_COOKIE_SECURE` | `false` | `true` con HTTPS (cookies `Secure` y HSTS) |
| `VDP_TRUST_PROXY_HEADERS` | `false` | `true` detrás de nginx para leer la IP real (`X-Forwarded-For`) |
| `VDP_DATABASE_URL` | `sqlite:///data/app.db` | Cualquier URL de SQLAlchemy (SQLite o PostgreSQL) |
| `VDP_DATA_DIR` / `VDP_DOWNLOADS_DIR` / `VDP_LOG_FILE` | `data/…` | Rutas de datos, archivos temporales y log rotativo |
| `VDP_MAX_CONCURRENT_JOBS` | `3` | Descargas simultáneas (editable en /admin) |
| `VDP_MAX_QUEUE_SIZE` | `100` | Máximo de trabajos en cola |
| `VDP_MAX_FILESIZE_MB` | `2048` | Tamaño máximo por archivo |
| `VDP_MAX_DURATION_SECONDS` | `10800` | Duración máxima del video |
| `VDP_JOB_TIMEOUT_SECONDS` | `1800` | Tiempo máximo de procesamiento por trabajo |
| `VDP_FILE_TTL_MINUTES` | `60` | Minutos que se conserva cada archivo |
| `VDP_STORAGE_QUOTA_MB` | `20480` | Si se supera, no se aceptan trabajos nuevos |
| `VDP_ANALYZE_CACHE_MINUTES` | `20` | Caché de análisis por enlace |
| `VDP_CLIENT_IP_HEADER` | vacío | Cabecera con la IP real del visitante (`true-client-ip` en Render) |
| `VDP_PAYPAL_CLIENT_ID` / `VDP_PAYPAL_CLIENT_SECRET` | vacío | Credenciales de la app de PayPal |
| `VDP_PAYPAL_MODE` | `sandbox` | `sandbox` (pruebas) o `live` (cobros reales) |
| `VDP_PAYPAL_PLAN_ID` | vacío | Plan mensual (se crea con `scripts/paypal_setup.py`) |
| `VDP_PAYPAL_WEBHOOK_ID` | vacío | ID del webhook de PayPal (para verificar firmas) |
| `VDP_PADDLE_API_KEY` | vacío | Clave de API de Paddle (servidor, secreta) |
| `VDP_PADDLE_CLIENT_TOKEN` | vacío | Token de cliente de Paddle (público, para Paddle.js) |
| `VDP_PADDLE_PRICE_ID` | vacío | Precio mensual (se crea con `scripts/paddle_setup.py`) |
| `VDP_PADDLE_WEBHOOK_SECRET` | vacío | Clave secreta del destino de notificaciones (firma HMAC) |
| `VDP_PADDLE_ENVIRONMENT` | `sandbox` | `sandbox` (pruebas) o `production` (cobros reales) |
| `VDP_DESKTOP_LATEST_VERSION` | vacío | Última versión publicada de la app de Windows (aviso de actualización) |
| `VDP_DESKTOP_DOWNLOAD_URL` | vacío | Enlace `https://` al instalador (`/descargar-app`) |
| `VDP_STRIPE_SECRET_KEY` | vacío | Clave secreta de Stripe; vacía = suscripción deshabilitada |
| `VDP_STRIPE_WEBHOOK_SECRET` | vacío | Secreto del webhook de Stripe (`whsec_…`) |
| `VDP_STRIPE_PRICE_ID` | vacío | Precio de Stripe opcional; si falta se usa `VDP_PREMIUM_PRICE_CENTS` |
| `VDP_PREMIUM_PRICE_CENTS` / `VDP_PREMIUM_CURRENCY` | `500` / `usd` | Precio mensual (5 USD) |
| `VDP_PUBLIC_BASE_URL` | `http://localhost:8000` | URL pública para volver de Stripe |
| `VDP_ENABLE_TEST_ADAPTER` | `false` | Solo pruebas automatizadas (habilita 127.0.0.1) |

Los límites de solicitudes, planes (gratuito/premium), publicidad y adaptadores se editan en `/admin`
y se guardan en la tabla `settings`.

## Producción

```bash
cp .env.example .env
```

Completa `VDP_SECRET_KEY`, `VDP_ADMIN_PASSWORD`, coloca los certificados en `deploy/certs/` y:

```bash
docker compose up -d --build
```

Después, verifica las plataformas desde el propio servidor (ver abajo). Guía completa, dimensionamiento
y escalado: [docs/DEPLOY.md](docs/DEPLOY.md).

## Pruebas

```bash
.venv/bin/python -m pytest -q tests
```

Resultado en el entorno de desarrollo: **137 pruebas superadas, 13 omitidas** (las omitidas son las
pruebas en vivo, que requieren internet). Cubren:

- **Seguridad:** 15 rangos de IP privadas/reservadas, 15 tipos de URL maliciosas (esquemas `file:`,
  `javascript:`, credenciales en la URL, puertos, IP directas, dominios internos), DNS rebinding,
  filtro de salida por hilo, cabeceras CSP, CSRF del panel, bloqueo de IP, límite de solicitudes.
- **Detector:** 21 formatos de enlace (Shorts, Reels, Watch, posts, clips, VODs, enlaces cortos) y que
  cada extractor de yt-dlp referenciado exista y acepte el enlace.
- **Opciones:** selección de formatos, fusión video+audio, “sin audio”, MP3, exclusión de DRM y
  storyboards, sin resoluciones inventadas, tamaño desconocido conservado como desconocido.
- **Extremo a extremo con medios reales:** FFmpeg genera un HLS (360p combinado y 720p con audio
  separado) servido por HTTP local; se analiza con yt-dlp real y se descargan las 5 opciones,
  comprobando con `ffprobe` resolución, presencia/ausencia de audio y códec MP3; además `Range`,
  deduplicación, aislamiento entre usuarios, progreso en vivo, cancelación + reintento, contenido 403,
  enlace sin video, historial y borrado, limpieza por TTL y verificación de adaptadores.
- **Monetización:** 2 anuncios obligatorios (no se pueden saltar, ni completar antes de tiempo, ni reutilizar,
  ni usar los de otro usuario), sesión de pago de 5 USD/mes, webhooks firmados con la librería oficial de
  Stripe (alta, cancelación, pago fallido, firma inválida), confirmación al volver del pago, restauración
  con código y límite de 3 navegadores, estadísticas de ingresos y migración de bases de datos antiguas.
- **PayPal:** suscripción completa (crear → aprobar → volver → Premium), nadie puede reclamar la suscripción
  de otro, rechazo de planes distintos, cancelación conservando el mes pagado, webhooks con firma verificada
  y estado siempre consultado en la API de PayPal (un evento falso no cambia nada), pago fallido y renovación.
- **Paddle:** pago con tarjeta completo (transacción → pago → confirmación → Premium), pago pendiente,
  nadie puede reclamar el pago de otro, rechazo de precios distintos e identificadores manipulados,
  cancelación conservando el mes pagado, portal del cliente, webhooks con firma HMAC (firma ausente,
  incorrecta, con otro secreto o caducada), estado siempre consultado en la API, activación solo por webhook,
  acciones reservadas a quien pagó, CSP de `/pagar` y PayPal + Paddle activos a la vez.

Pruebas en vivo contra las plataformas reales (con enlaces que tengas derecho a descargar):

```bash
VDP_LIVE=1 VDP_LIVE_TIKTOK=https://... VDP_LIVE_YOUTUBE=https://... VDP_LIVE_FACEBOOK=https://... VDP_LIVE_INSTAGRAM=https://... .venv/bin/python -m pytest tests/test_live_platforms.py -v
```

Marcar plataformas como verificadas en el servidor de producción (también desde `/admin → Plataformas`):

```bash
python scripts/verify_platforms.py tiktok=https://www.tiktok.com/@cuenta/video/123 youtube=https://youtu.be/ID
```

## Estado de las plataformas

| Plataforma | Adaptador | Estado | Notas |
|---|---|---|---|
| TikTok | `TikTok`, `vm.tiktok` | Implementado, **pendiente de verificación en vivo** | Solo videos públicos |
| YouTube / Shorts | `youtube` | Implementado, **pendiente de verificación en vivo** | Sus términos limitan la descarga; requiere Deno/Node para algunos formatos |
| Facebook / Watch / Reels | `facebook`, `facebook:reel` | Implementado, **pendiente de verificación en vivo** | Solo público; `fb.watch` se expande de forma segura |
| Instagram (Reels, posts) | `Instagram` | Implementado, **pendiente de verificación en vivo** | Instagram exige sesión para gran parte del contenido: sin cookies, solo funciona lo que sirva anónimamente |
| X (Twitter) | `twitter` | Implementado, pendiente | Solo publicaciones públicas |
| Vimeo | `vimeo` | Implementado, pendiente | Sin videos con contraseña ni de pago |
| Dailymotion | `dailymotion` | Implementado, pendiente | |
| Reddit | `Reddit` | Implementado, pendiente | `redd.it` se expande de forma segura |
| Pinterest | `Pinterest` | Implementado, pendiente | `pin.it` se expande de forma segura |
| Twitch (clips/VOD) | `twitch:clips`, `twitch:vod` | **Desactivado por defecto** | Actívalo solo para contenido que el titular permita descargar; directos no |

**Por qué “pendiente”:** el entorno donde se desarrolló bloquea por red todas estas plataformas, así que
no fue posible ejecutar una descarga real contra ninguna de ellas. Lo verificado allí es todo el sistema
con medios reales servidos localmente y que cada extractor reconoce los enlaces. La aplicación muestra
“EN VERIFICACIÓN” en cada plataforma hasta que pase la verificación real en tu servidor
(`scripts/verify_platforms.py` o `/admin`); solo entonces aparece como “VERIFICADA”.

**Alternativas oficiales** cuando una plataforma no permita descargar: la opción “Guardar video” de
TikTok (si el creador la habilitó), las descargas sin conexión de YouTube Premium, “Descargar tus datos”
de Meta (Facebook/Instagram) para tu propio contenido, o el botón de descarga de Vimeo cuando el autor lo
activa.
