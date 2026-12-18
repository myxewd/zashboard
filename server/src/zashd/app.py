"""FastAPI application factory for zashd."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from .api import auth as auth_api
from .api import config as config_api
from .api import health as health_api
from .api import image as image_api
from .api import proxy as proxy_api
from .auth.oidc import OIDCService
from .auth.sessions import SessionManager, clear_session_cookie
from .config import AppConfig
from .db import create_engine, create_sessionmaker
from .errors import ApiError, error_payload
from .middleware import ZashdHTTPMiddleware
from .services.config_store import ConfigStore
from .services.image_proxy import ImageProxy
from .services.proxy import ProxyService

logger = logging.getLogger("zashd.app")


def create_app(
    config: AppConfig,
    *,
    engine=None,
    session_factory=None,
    oidc_service: OIDCService | None = None,
    image_proxy: ImageProxy | None = None,
    proxy_service: ProxyService | None = None,
) -> FastAPI:
    """Build the FastAPI app.

    Optional keyword arguments let tests inject a SQLite engine, fake transports
    or service instances. In production only the config is passed.
    """
    owns_engine = engine is None
    if engine is None:
        engine = create_engine(config)
    if session_factory is None:
        session_factory = create_sessionmaker(engine)

    config_store = ConfigStore(config, session_factory, engine)
    sessions = SessionManager(config, session_factory)
    oidc = oidc_service or OIDCService(config)
    image = image_proxy or ImageProxy(config)
    proxy = proxy_service or ProxyService(config, config_store)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await proxy.aclose()
            await image.aclose()
            if owns_engine:
                await engine.dispose()

    app = FastAPI(
        title="zashd",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.config = config
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.config_store = config_store
    app.state.sessions = sessions
    app.state.oidc = oidc
    app.state.image_proxy = image
    app.state.proxy_service = proxy
    app.state.owns_engine = owns_engine

    # Signed, short-lived cookie for the OIDC transaction (state/nonce/PKCE
    # verifier/return_to). The authenticated session itself is opaque + DB-backed.
    app.add_middleware(
        SessionMiddleware,
        secret_key=config.oidc_transaction_secret,
        session_cookie=config.oidc_transaction_cookie_name,
        max_age=config.auth.oidc.transaction_ttl_seconds,
        path=config.server.cookie_path,
        same_site="lax",
        https_only=config.session.cookie_secure,
    )
    app.add_middleware(ZashdHTTPMiddleware, config=config)

    @app.exception_handler(ApiError)
    async def _api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
        headers = {"Cache-Control": "no-store", **exc.headers}
        response = JSONResponse(
            status_code=exc.status_code,
            content=error_payload(exc.code, exc.message),
            headers=headers,
        )
        if exc.clear_session_cookie:
            clear_session_cookie(response, config)
        return response

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content=error_payload("validation_error", "Invalid request"),
            headers={"Cache-Control": "no-store"},
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {
            400: "bad_request",
            401: "unauthenticated",
            403: "forbidden",
            404: "not_found",
            405: "method_not_allowed",
            409: "revision_conflict",
            413: "payload_too_large",
            429: "rate_limited",
        }.get(exc.status_code, "http_error")
        message = {
            404: "Resource not found",
            405: "Method not allowed",
        }.get(exc.status_code, "Request failed")
        headers = {"Cache-Control": "no-store"}
        if exc.headers:
            headers.update({k: v for k, v in exc.headers.items() if k.lower() in ("allow", "retry-after")})
        return JSONResponse(status_code=exc.status_code, content=error_payload(code, message), headers=headers)

    @app.exception_handler(Exception)
    async def _unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None)
        logger.error("unhandled_error", extra={"request_id": request_id, "error_type": type(exc).__name__})
        return JSONResponse(
            status_code=500,
            content=error_payload("internal_error", "Internal server error"),
            headers={"Cache-Control": "no-store"},
        )

    app.include_router(health_api.router)
    app.include_router(auth_api.router)
    app.include_router(config_api.router)
    app.include_router(image_api.router)
    app.include_router(proxy_api.router)
    return app


async def close_app(app: FastAPI) -> None:
    """Close resources created by create_app (tests that do not use lifespan)."""
    try:
        await app.state.proxy_service.aclose()
    finally:
        try:
            await app.state.image_proxy.aclose()
        finally:
            if getattr(app.state, "owns_engine", False):
                await app.state.engine.dispose()
