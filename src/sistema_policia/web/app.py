from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from sistema_policia.config import Settings
from sistema_policia.db import connect_db, init_db
from sistema_policia.security import LoginRateLimiter, garantir_admin_inicial
from sistema_policia.services.alertas import verificar_e_disparar_alertas
from sistema_policia.services.notificacoes import NotificationBroker
from sistema_policia.web import (
    routes_admin,
    routes_auth,
    routes_dashboard,
    routes_despachos,
    routes_notificacoes,
    routes_processos,
    routes_triagem,
)
from sistema_policia.web.deps import STATIC_DIR, fechar_db_request, obter_usuario_atual

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        cfg.ensure_dirs()
        conn = connect_db(cfg.db_path)
        init_db(conn)
        garantir_admin_inicial(conn, cfg)
        app.state.settings = cfg
        app.state.db = conn
        app.state.broker = NotificationBroker()
        app.state.login_limiter = LoginRateLimiter(
            cfg.login_max_attempts,
            cfg.login_window_seconds,
            cfg.login_lockout_seconds,
        )

        async def _worker_alertas() -> None:
            while True:
                try:
                    await asyncio.sleep(cfg.alert_check_interval_seconds)
                    bg_conn = connect_db(cfg.db_path)
                    try:
                        verificar_e_disparar_alertas(bg_conn, cfg, app.state.broker)
                    finally:
                        bg_conn.close()
                except asyncio.CancelledError:
                    break
                except Exception:
                    logger.warning("Falha ao verificar alertas de prazo", exc_info=True)

        alert_task = None
        if cfg.alert_check_interval_seconds > 0:
            alert_task = asyncio.create_task(_worker_alertas())

        try:
            yield
        finally:
            if alert_task is not None:
                alert_task.cancel()
                try:
                    await alert_task
                except asyncio.CancelledError:
                    pass
            conn.close()

    app = FastAPI(
        title="PCCE GABDG — Catalogação e Distribuição Suite",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        try:
            response = await call_next(request)
        finally:
            fechar_db_request(request)
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; frame-src 'self' blob:; object-src 'self' blob:; style-src 'self' 'unsafe-inline'; frame-ancestors 'self'",
        )
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if cfg.cookie_secure or request.url.scheme == "https":
            response.headers.setdefault(
                "Strict-Transport-Security",
                f"max-age={cfg.hsts_max_age}; includeSubDomains",
            )
        return response

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/healthz")
    def healthz():
        return JSONResponse({"status": "ok"})

    @app.get("/")
    def root_redirect(request: Request):
        usuario = obter_usuario_atual(request)
        if usuario is None:
            return RedirectResponse(url="/login", status_code=303)
        return RedirectResponse(url=routes_auth.destino_inicial(usuario), status_code=303)

    app.include_router(routes_auth.router)
    app.include_router(routes_dashboard.router)
    app.include_router(routes_triagem.router)
    app.include_router(routes_despachos.router)
    app.include_router(routes_processos.router)
    app.include_router(routes_notificacoes.router)
    app.include_router(routes_admin.router)

    return app
