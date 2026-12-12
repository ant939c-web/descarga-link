# API de Video Downloader Pro

Base: `/api`. Formato JSON. Documentación interactiva (OpenAPI): `/api/docs`.

**Errores** — siempre con esta forma y un código HTTP adecuado:

```json
{ "error": { "code": "private", "message": "El contenido es privado. Solo se pueden procesar publicaciones públicas." } }
```

Códigos frecuentes: `invalid_url`, `unsupported_platform`, `platform_disabled`, `dns_failed`, `blocked_network`,
`private`, `restricted`, `login_required`, `age_restricted`, `paid`, `drm`, `live`, `geo_blocked`, `unavailable`,
`no_video`, `no_formats`, `too_large`, `too_long`, `premium_required`, `quota`, `too_many_active`, `busy`,
`storage_full`, `rate_limited` (con cabecera `Retry-After`), `analysis_expired`, `not_found`.

**Identidad** — el servidor asigna una cookie firmada `vdp_uid` (anónima) en la primera petición. El historial y
las descargas pertenecen a esa cookie.

## Públicas

### `GET /api/health`
`{"status":"ok","ffmpeg":true,"queue":0,"running":0}`

### `GET /api/platforms`
Plataformas activas: `key`, `name`, `color`, `domains`, `allow_audio_extraction`, `notes`, `verified`.

### `GET /api/me`
Plan (`name`, `daily_downloads`, `max_filesize_mb`, `max_height`, `ads`), `downloads_today`, límites
públicos y lista de espacios publicitarios activos (`ads`).

### `POST /api/analyze`
Cuerpo: `{"url": "https://www.tiktok.com/@u/video/123"}` (acepta también texto compartido que contenga el enlace).
Límite: `analyze_per_minute` por IP.

Respuesta:
```json
{
  "token": "3f…",                       // úsalo para crear descargas (válido ~20 min)
  "platform": {"key": "tiktok", "name": "TikTok", "color": "#25f4ee", ...},
  "content_type": {"key": "video", "label": "Video"},   // video | short | reel | post | clip | vod
  "url": "...", "title": "...", "uploader": "...", "duration": 15.2,
  "thumbnail": "/api/thumbnail/3f…",    // proxy seguro de la miniatura
  "width": 1080, "height": 1920, "too_long": false,
  "options": [
    {"id": "v1080", "kind": "video", "label": "1080p Full HD", "ext": "mp4", "width": 1080, "height": 1920,
     "fps": 30, "vcodec": "h264", "acodec": "aac", "size_bytes": 5242880, "size_approx": false,
     "has_audio": true, "original": true, "restricted": null},
    {"id": "n1080", "kind": "video_noaudio", ...},
    {"id": "mp3", "kind": "audio", "label": "MP3 192 kbps", "ext": "mp3", "size_bytes": 364800, "size_approx": true, ...}
  ]
}
```
`kind`: `video` (con audio), `video_noaudio`, `audio`. `size_bytes: null` = la plataforma no informa el tamaño.
`restricted`: `null`, `"premium"` (resolución por encima del plan) o `"too_large"`.

### `POST /api/analyze/batch`
`{"urls": ["...", "..."]}` (máx. 10) → `{"items": [{"input": "...", "ok": true, "result": {...}} | {"ok": false, "error": {...}}]}`

### `GET /api/thumbnail/{token}`
Miniatura del último análisis (solo `image/*`, máx. 5 MB, con protección SSRF).

### `POST /api/downloads`
`{"token": "3f…", "option_id": "v720"}` → `201 {"job": Job, "deduplicated": false}`.
Si ya existe el mismo trabajo activo o completado, devuelve ese con `deduplicated: true` (sin descargar de nuevo).

**Job**:
```json
{"id": "a1b2…", "platform": "tiktok", "url": "...", "title": "...", "option_id": "v720",
 "option_label": "Video 720p HD", "kind": "video", "ext": "mp4",
 "status": "running",                 // queued | running | processing | completed | failed | canceled | expired
 "progress": 42.5, "downloaded_bytes": 1048576, "total_bytes": 2467000, "speed": 524288, "eta": 3,
 "queue_position": null, "file_name": null, "file_size": null, "estimated_bytes": 2467000,
 "error": null, "attempts": 1, "created_at": "...Z", "finished_at": null,
 "download_url": null}                // "/api/downloads/{id}/file" cuando status = completed
```

### `GET /api/downloads?ids=a,b,c`
Estado actual de esos trabajos (máx. 50). Sin `ids`: los trabajos activos del usuario. Consultar cada ~1 s.

### `GET /api/downloads/{id}` · `POST /api/downloads/{id}/cancel` · `POST /api/downloads/{id}/retry`
Cancelar funciona en cola o en curso. Reintentar aplica a `failed`, `canceled` o `expired`.

### `GET /api/downloads/{id}/file`
Transmite el archivo (`Content-Disposition: attachment`). Admite `Range` → `206 Partial Content` para reanudar.
`?inline=1` para reproducir en el navegador. `409` si no está listo, `410` si expiró.

### `GET /api/history?page=1&size=20` · `DELETE /api/history/{id}` · `DELETE /api/history`
Historial del usuario (`has_more` para paginar). Borrar oculta la entrada (y cancela si está activa).

### Anuncios por descarga (plan gratuito)
`GET /api/me` indica `ads_per_download` (0 para Premium) y `ad_seconds`.

1. `POST /api/ads/gate` `{"token", "option_id"}` → `{"gate_id", "required": 2, "seconds": 15, "ads": [{"index": 0, "url": "/api/ad/download_1"}, ...]}`
2. Para cada anuncio en orden: `POST /api/ads/gate/{gate_id}/start/{i}` (devuelve `remaining`), mostrar `url` en un
   `<iframe sandbox>` y, pasado el tiempo, `POST /api/ads/gate/{gate_id}/complete/{i}` (`425 too_early` si se adelanta).
3. `POST /api/downloads` con `"gate_id"`. Sin él, un usuario gratuito recibe `402 ads_required`. La puerta es de un solo
   uso y vale solo para ese `token` + `option_id`.

### Premium (PayPal, Paddle o Stripe)
| Método y ruta | Descripción |
|---|---|
| `GET /api/billing/status` | `premium`, suscripción (estado, renovación, `access_code`, `provider`, `can_cancel`) y `billing.providers` |
| `POST /api/billing/checkout` | `{"provider": "paypal"\|"paddle"\|"stripe"}` (opcional; por defecto PayPal) → `{"url"}` para redirigir |
| `GET /api/billing/paypal/return` | PayPal vuelve aquí con `subscription_id`; se verifica en la API y redirige a `/#/premium` |
| `POST /api/billing/cancel` | Cancela la suscripción de PayPal o Paddle (solo quien pagó); conserva Premium hasta fin de periodo |
| `GET /api/billing/paddle/config` | Token **público** de cliente y entorno para Paddle.js |
| `POST /api/billing/paddle/confirm/{txn_id}` | Tras pagar en `/pagar`: verifica la transacción en la API de Paddle y activa Premium (`409 payment_pending` si aún no está lista) |
| `POST /api/billing/paddle/webhook` | Webhook de Paddle (firma HMAC `Paddle-Signature`, máx. 5 min de antigüedad) |
| `POST /api/billing/paypal/webhook` | Webhook de PayPal (firma verificada con la API de PayPal) |
| `POST /api/billing/confirm/{session_id}` | Al volver de Stripe confirma y activa (respaldo del webhook) |
| `POST /api/billing/portal` | Portal de cliente de Stripe para cambiar tarjeta o cancelar → `{"url"}` |
| `POST /api/billing/restore` | `{"code": "VDP-XXXX-XXXX-XXXX"}` activa Premium en este navegador (máx. 3) |
| `POST /api/billing/webhook` | Webhook de Stripe (firma `Stripe-Signature` verificada) |

### `GET /api/ad/{slot}`
Documento HTML aislado de un espacio publicitario (para `<iframe sandbox>`).

## Administración (`/api/admin`)

Sesión: `POST /login {"password": "..."}` fija la cookie `vdp_admin` (8 h). Todas las peticiones que
modifican estado deben enviar la cabecera `X-Requested-With: vdp` (protección CSRF).

| Método y ruta | Descripción |
|---|---|
| `POST /login`, `POST /logout`, `GET /me` | Sesión |
| `GET /stats?days=14` | Usuarios, trabajos por estado, plataformas más usadas, serie diaria, cola, almacenamiento, errores 24 h |
| `GET /storage` · `POST /cleanup` | Consumo de almacenamiento · limpieza inmediata |
| `GET /users?q=&page=` · `PATCH /users/{id}` | Usuarios · `{"plan": "free"\|"premium", "blocked": bool, "note": "..."}` |
| `GET /downloads?status=&platform=&page=` · `POST /downloads/{id}/cancel` | Descargas realizadas |
| `GET /errors?source=&page=` · `DELETE /errors` | Registro de errores |
| `GET /settings` · `PUT /settings/{limits\|plans\|ads\|abuse}` | Configuración (validada: claves y tipos) |
| `GET /adapters` · `PATCH /adapters/{key}` | Adaptadores · `{"enabled": bool}` |
| `POST /adapters/{key}/verify` | `{"url": "..."}` análisis + descarga real; marca `verified` solo si todo funciona |
| `GET /subscriptions` | Suscripciones: correo, estado, renovación, navegadores, IDs de Stripe |
| `PUT /settings/monetization` | `{"ad_gate_enabled", "ads_per_download", "ad_seconds"}` |
| `GET /blocks` · `POST /blocks` · `DELETE /blocks/{ip}` | Bloqueos por abuso · `{"ip", "reason", "minutes"}` (sin minutos = permanente) |

### App de escritorio

| Endpoint | Descripción |
|---|---|
| `POST /api/license/activate` | `{"device_id", "code"}` → valida el código de acceso para una instalación de la app (máx. 3 dispositivos) |
| `POST /api/license/status` | `{"device_id"}` → `{"active", "current_period_end", "provider"}` |
| `POST /api/license/deactivate` | `{"device_id"}` → libera el puesto |
| `GET /api/desktop/latest` | Última versión publicada y enlace al instalador |

Solo dentro de la app (127.0.0.1, con token de sesión): `GET /api/desktop/info`, `POST /api/desktop/save/{id}`,
`POST /api/desktop/reveal/{id}`, `POST /api/desktop/open-folder`, `POST /api/desktop/open/{premium|site|terms|privacy|update}`,
`POST /api/desktop/license/{activate|refresh|deactivate}`.
