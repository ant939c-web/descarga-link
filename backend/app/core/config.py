"""Configuración central leída de variables de entorno (prefijo VDP_)."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="VDP_", env_file=".env", extra="ignore")

    app_name: str = "Video Downloader Pro"
    environment: str = "development"  # development | production | test
    secret_key: str = "change-me-in-production"
    admin_password: str = ""  # vacío = panel admin deshabilitado

    database_url: str = f"sqlite:///{BASE_DIR / 'data' / 'app.db'}"
    data_dir: Path = BASE_DIR / "data"
    downloads_dir: Path = BASE_DIR / "data" / "downloads"
    frontend_dir: Path = BASE_DIR / "frontend"
    log_file: Path = BASE_DIR / "data" / "logs" / "app.log"

    # Valores iniciales; luego se editan desde el panel admin (tabla settings).
    max_concurrent_jobs: int = 3
    max_queue_size: int = 100
    max_filesize_mb: int = 2048
    max_duration_seconds: int = 3 * 3600
    job_timeout_seconds: int = 30 * 60
    file_ttl_minutes: int = 60
    analyze_cache_minutes: int = 20
    storage_quota_mb: int = 20480

    # Pagos (Stripe). Sin STRIPE_SECRET_KEY el botón de suscripción se oculta.
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""
    stripe_price_id: str = ""            # opcional: si se omite se crea el precio en línea
    premium_price_cents: int = 500       # 5,00 USD
    premium_currency: str = "usd"
    public_base_url: str = "http://localhost:8000"
    # PayPal (disponible en República Dominicana y la mayoría de países)
    paypal_client_id: str = ""
    paypal_client_secret: str = ""
    paypal_plan_id: str = ""             # P-XXXX, se crea con scripts/paypal_setup.py
    paypal_webhook_id: str = ""          # ID del webhook en el panel de desarrollador de PayPal
    paypal_mode: str = "sandbox"         # sandbox | live
    # Paddle Billing (tarjeta directa; se puede registrar como persona individual, sin empresa)
    paddle_api_key: str = ""             # clave de API del servidor (pdl_live_/pdl_sdbx_...)
    paddle_client_token: str = ""        # token PÚBLICO para Paddle.js (live_/test_...)
    paddle_price_id: str = ""            # pri_..., se crea con scripts/paddle_setup.py
    paddle_webhook_secret: str = ""      # clave secreta del destino de notificaciones
    paddle_environment: str = "sandbox"  # sandbox | production

    # Detrás de un proxy inverso (nginx) para obtener la IP real del cliente.
    trust_proxy_headers: bool = False
    # Cabecera de IP real puesta por el proxy de confianza (en Render: "true-client-ip", de Cloudflare).
    # Se prefiere a X-Forwarded-For, que en algunos proxies el cliente puede falsificar.
    client_ip_header: str = ""
    # SOLO para pruebas automatizadas: permite el adaptador de pruebas y hosts locales.
    enable_test_adapter: bool = False
    cookie_secure: bool = False


@lru_cache
def get_settings() -> Settings:
    return Settings()
