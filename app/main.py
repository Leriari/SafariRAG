"""FastAPI application factory."""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from starlette.middleware.sessions import SessionMiddleware

from app.config import Settings, get_settings
from app.db import make_engine, make_sessionmaker
from app.security import LoginRequired

log = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    app = FastAPI(title="Safari Quote Assistant")
    app.state.settings = settings
    app.state.engine = make_engine(settings.database_url)
    app.state.SessionLocal = make_sessionmaker(app.state.engine)

    from app.channels.factory import build_channel
    from app.llm.factory import build_llm

    app.state.llm = build_llm(settings)
    app.state.channel = build_channel(settings)

    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.secret_key,
        session_cookie="sqa_session",
        same_site="lax",
        max_age=60 * 60 * 12,
    )

    @app.exception_handler(LoginRequired)
    async def _login_required(request: Request, _exc: LoginRequired):
        return RedirectResponse("/login", status_code=303)

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True, "llm": app.state.llm.name, "channel": app.state.channel.name}

    from app.admin.catalog import router as catalog_router
    from app.admin.crud import router as crud_router
    from app.admin.routes import router as admin_router
    from app.channels.devchat import router as devchat_router
    from app.channels.whatsapp import router as whatsapp_router

    app.include_router(admin_router)
    app.include_router(catalog_router)
    app.include_router(crud_router)
    app.include_router(devchat_router)
    app.include_router(whatsapp_router)
    return app


app = create_app()
