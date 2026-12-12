# Despliegue en producción

## Requisitos del servidor

| Recurso | Mínimo | Recomendado |
|---|---|---|
| CPU | 2 vCPU | 4 vCPU (FFmpeg usa CPU al fusionar/convertir) |
| RAM | 2 GB | 4 GB (los archivos se transmiten por bloques; la RAM no crece con el tamaño del video) |
| Disco | 20 GB libres | según `VDP_STORAGE_QUOTA_MB` + margen |
| Software | Docker + Docker Compose | — |

Salida a internet hacia las plataformas que actives. Ninguna entrada salvo 80/443 en nginx.

## Pasos

1. `cp .env.example .env` y completa:
   - `VDP_SECRET_KEY` → `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`
   - `VDP_ADMIN_PASSWORD` → contraseña larga y única
   - `VDP_COOKIE_SECURE=true`, `VDP_TRUST_PROXY_HEADERS=true`
2. Certificados TLS en `deploy/certs/fullchain.pem` y `privkey.pem` (p. ej. Let's Encrypt/certbot).
3. Ajusta `server_name` en `deploy/nginx.conf`.
4. `docker compose up -d --build`
5. Comprueba `https://tu-dominio/api/health` → `{"status":"ok","ffmpeg":true,...}`.
6. Entra a `/admin`, revisa límites y planes, activa/desactiva adaptadores según tu política.
7. Verifica cada plataforma con un enlace público que tengas derecho a descargar:
   `docker compose exec app python /app/scripts/verify_platforms.py tiktok=https://...`
8. Completa los datos del responsable en `frontend/privacy.html` y `frontend/terms.html`
   (son plantillas; revísalas con asesoría legal).

## Mantenimiento

- **Actualizar yt-dlp** con frecuencia (las plataformas cambian a menudo):
  `docker compose build --no-cache app && docker compose up -d`. Vuelve a verificar las plataformas.
- **Copias de seguridad:** el volumen `vdp-data` contiene `app.db` (usuarios, historial, configuración).
  Los archivos de `downloads/` son temporales y no necesitan respaldo.
- **Logs:** `data/logs/app.log` (rotativo, 5 × 10 MB) y el registro de errores en `/admin → Errores`.
- La limpieza de archivos expirados corre cada minuto; también puede lanzarse desde `/admin`.

## Rendimiento y escalado

- El servidor es asíncrono: un proceso atiende muchas conexiones simultáneas; las descargas corren en
  hilos con el límite de concurrencia configurado y el resto espera en una cola con prioridad
  (Premium tiene prioridad).
- Análisis simultáneos del mismo enlace se agrupan en una sola extracción y se cachean.
- Los archivos se envían con `sendfile`/bloques y nginx no los almacena en búfer.
- **Un solo proceso por instancia**: la cola, el limitador de solicitudes y el progreso en vivo están en
  memoria. Para escalar horizontalmente, los puntos de extensión son `RateLimiter` (core/security.py) y
  `JobManager` (services/jobs.py): sustituirlos por Redis (p. ej. RQ/arq) y usar PostgreSQL en
  `VDP_DATABASE_URL` y almacenamiento compartido para `downloads/`. Esto **no** está implementado todavía.

## Seguridad adicional recomendada

- Además del filtro SSRF de la aplicación, bloquea en el firewall del host/contenedor la salida hacia
  redes privadas y el endpoint de metadatos de la nube (169.254.169.254).
- Ejecuta el contenedor sin privilegios (el Dockerfile ya usa un usuario no root).
- Mantén el panel `/admin` con contraseña fuerte; considera restringirlo por IP en nginx.
