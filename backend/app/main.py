"""Punto de entrada de la aplicación FastAPI."""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware

from .api import admin, public
from .core.config import get_settings
from .core.db import init_engine
from .core.security import client_ip, is_ip_blocked
from .core.urlguard import install_egress_guard
from .services.errors import FriendlyError, log_error, setup_logging
from .services.jobs import manager

CSP = ("default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
       "frame-src 'self' https:; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
       "frame-ancestors 'none'")
# Solo la página /pagar carga Paddle.js (formulario de tarjeta servido por Paddle en su propio iframe).
PAY_CSP = ("default-src 'self'; script-src 'self' https://cdn.paddle.com; "
           "style-src 'self' 'unsafe-inline' https://cdn.paddle.com; "
           "img-src 'self' data: https://cdn.paddle.com https://paddle.s3.amazonaws.com; "
           "frame-src https://buy.paddle.com https://sandbox-buy.paddle.com; "
           "connect-src 'self' https://cdn.paddle.com https://checkout-service.paddle.com "
           "https://sandbox-checkout-service.paddle.com; object-src 'none'; base-uri 'none'; form-action 'self'; "
           "frame-ancestors 'none'")


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    setup_logging()
    if s.environment == "production":
        if s.secret_key in ("", "change-me-in-production") or len(s.secret_key) < 32:
            raise RuntimeError("VDP_SECRET_KEY debe definirse (mínimo 32 caracteres) en producción.")
        if s.enable_test_adapter:
            raise RuntimeError("VDP_ENABLE_TEST_ADAPTER no puede activarse en producción.")
    s.downloads_dir.mkdir(parents=True, exist_ok=True)
    init_engine()
    install_egress_guard()
    await manager.start()
    yield
    await manager.stop()


def create_app() -> FastAPI:
    s = get_settings()
    app = FastAPI(title=s.app_name, version="1.0.0", lifespan=lifespan,
                  docs_url="/api/docs", redoc_url=None, openapi_url="/api/openapi.json")
    app.add_middleware(GZipMiddleware, minimum_size=1024)

    @app.middleware("http")
    async def security_mw(request: Request, call_next):
        if request.url.path.startswith("/api/") and is_ip_blocked(client_ip(request)):
            return JSONResponse({"error": {"code": "blocked", "message": "Acceso bloqueado por abuso."}}, 403)
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if not request.url.path.startswith("/api/") or request.url.path == "/api/docs":
            if request.url.path != "/api/docs":
                response.headers.setdefault("Content-Security-Policy", CSP)
        if s.cookie_secure:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        return response

    @app.exception_handler(FriendlyError)
    async def friendly(_, exc: FriendlyError):
        return JSONResponse({"error": {"code": exc.code, "message": exc.message}}, exc.status)

    @app.exception_handler(HTTPException)
    async def http_exc(_, exc: HTTPException):
        detail = exc.detail if isinstance(exc.detail, dict) else {"code": "error", "message": str(exc.detail)}
        return JSONResponse({"error": detail}, exc.status_code, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation(_, exc: RequestValidationError):
        return JSONResponse({"error": {"code": "invalid_request", "message": "Datos inválidos en la solicitud.",
                                       "fields": [".".join(map(str, e["loc"])) for e in exc.errors()]}}, 422)

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        log_error("api", f"Error no controlado en {request.url.path}", exc=exc, ip=client_ip(request))
        return JSONResponse({"error": {"code": "internal", "message": "Error interno del servidor."}}, 500)

    app.include_router(public.router)
    app.include_router(admin.router)

    fe = s.frontend_dir
    pages = {"/": "index.html", "/admin": "admin.html", "/privacidad": "privacy.html", "/terminos": "terms.html"}
    for route, file in pages.items():
        def make(f=file):
            async def page():
                return FileResponse(fe / f, headers={"Cache-Control": "no-cache"})
            return page
        app.add_api_route(route, make(), include_in_schema=False)

    async def pay_page():
        return FileResponse(fe / "pay.html", headers={
            "Cache-Control": "no-store", "Content-Security-Policy": PAY_CSP,
            # Paddle comprueba el dominio aprobado de la página que abre el checkout
            "Referrer-Policy": "strict-origin-when-cross-origin"})
    app.add_api_route("/pagar", pay_page, include_in_schema=False)
    app.mount("/", StaticFiles(directory=fe), name="static")
    return app


app = create_app()
