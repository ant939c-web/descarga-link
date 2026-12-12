FROM python:3.13-slim

# FFmpeg para fusionar video+audio, convertir a MP3 y quitar audio. Deno = runtime JS que yt-dlp
# necesita para algunos formatos de YouTube.
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates curl unzip \
    && curl -fsSL https://deno.land/install.sh | DENO_INSTALL=/usr/local sh \
    && apt-get purge -y unzip && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY backend ./backend
COPY frontend ./frontend
COPY scripts ./scripts

RUN useradd -r -u 10001 -m vdp && mkdir -p /app/data && chown -R vdp /app/data
# El contenedor arranca como root solo para dar permisos al disco persistente (Render lo monta como root);
# scripts/entrypoint.py cambia al usuario "vdp" antes de iniciar la app.

ENV VDP_ENVIRONMENT=production \
    VDP_DATA_DIR=/app/data \
    VDP_DOWNLOADS_DIR=/app/data/downloads \
    VDP_LOG_FILE=/app/data/logs/app.log \
    VDP_DATABASE_URL=sqlite:////app/data/app.db \
    VDP_TRUST_PROXY_HEADERS=true \
    PYTHONUNBUFFERED=1

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD curl -fs http://127.0.0.1:${PORT:-8000}/api/health || exit 1
WORKDIR /app/backend
# Un solo proceso: la cola, el limitador y el progreso viven en memoria (ver docs/DEPLOY.md).
# Puerto: variable PORT (Render la define) o 8000.
CMD ["python", "/app/scripts/entrypoint.py"]
