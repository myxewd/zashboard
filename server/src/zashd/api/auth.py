"""Authentication API: OIDC login/callback, session identity and local logout."""

from __future__ import annotations

import logging

import httpx
from authlib.common.errors import AuthlibBaseError
from authlib.integrations.base_client import OAuthError
from fastapi import APIRouter, Query, Request
from fastapi.responses import RedirectResponse, Response
from joserfc.errors import JoseError
from starlette.responses import HTMLResponse

from ..auth.oidc import OIDCClaimsError, OIDCError, OIDCMetadataError, OIDCService
from ..auth.pages import (
    forbidden_page,
    login_error_page,
    oidc_error_page,
    role_conflict_page,
)
from ..auth.sessions import (
    SessionManager,
    clear_session_cookie,
    compute_role,
    set_session_cookie,
)
from ..config import AppConfig
from ..errors import ApiError
from ..security import enforce_origin, validate_return_to
from .deps import app_config, oidc_service, require_authenticated, session_manager

logger = logging.getLogger("zashd.auth")
router = APIRouter()


def _safe_exc(exc: BaseException) -> str:
    code = getattr(exc, "error", None)
    if isinstance(code, str) and code:
        return f"{type(exc).__name__}({code})"
    return type(exc).__name__


@router.get("/auth/login")
async def login(
    request: Request,
    return_to: str | None = Query(default=None),
    prompt: str | None = Query(default=None),
) -> Response:
    config: AppConfig = app_config(request)
    if prompt is not None and prompt != "login":
        logger.info("auth login rejected: unsupported prompt")
        return login_error_page(config, status_code=400, message="Unsupported prompt value. Only prompt=login is accepted.")
    try:
        target = validate_return_to(return_to, config)
    except ApiError as exc:
        logger.info("auth login rejected return_to: %s", exc.code)
        return login_error_page(
            config,
            status_code=exc.status_code,
            message="The return URL is not allowed. Please start sign-in from the dashboard.",
        )
    service: OIDCService = oidc_service(request)
    try:
        response = await service.login_redirect(request, return_to=target, prompt_login=prompt == "login")
    except (OAuthError, AuthlibBaseError, OIDCError, httpx.HTTPError, RuntimeError) as exc:
        logger.warning("auth login failed before redirect: %s", _safe_exc(exc))
        service.clear_transaction(request)
        return oidc_error_page(config, status_code=502)
    except Exception as exc:  # pragma: no cover - defensive
        logger.error("auth login unexpected error: %s", type(exc).__name__)
        service.clear_transaction(request)
        return oidc_error_page(config, status_code=502)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/auth/callback")
async def callback(request: Request) -> Response:
    config: AppConfig = app_config(request)
    service: OIDCService = oidc_service(request)
    sessions: SessionManager = session_manager(request)

    try:
        token = await service.exchange_code(request)
    except OAuthError as exc:
        # state/nonce/PKCE/signature/aud/iss/exp failures and IdP error redirects
        error_code = getattr(exc, "error", None)
        logger.info("auth callback rejected: %s", _safe_exc(exc))
        service.clear_transaction(request)
        if error_code in ("server_error", "temporarily_unavailable"):
            return oidc_error_page(config, status_code=502)
        return login_error_page(
            config,
            status_code=400,
            title="Sign-in could not be completed",
            message="The sign-in response was invalid or expired. Please try again.",
        )
    except (AuthlibBaseError, JoseError) as exc:
        # Authlib's parse_id_token surfaces joserfc claim/signature errors
        # (expired, missing claim, bad signature, alg=none, ...) directly.
        logger.info("auth callback rejected: %s", _safe_exc(exc))
        service.clear_transaction(request)
        return login_error_page(config, status_code=400)
    except (OIDCError, httpx.HTTPError, RuntimeError) as exc:
        logger.warning("auth callback upstream failure: %s", _safe_exc(exc))
        service.clear_transaction(request)
        return oidc_error_page(config, status_code=502)
    except Exception as exc:  # pragma: no cover - defensive
        logger.error("auth callback unexpected error: %s", type(exc).__name__)
        service.clear_transaction(request)
        return oidc_error_page(config, status_code=502)

    raw_return = service.pop_return_to(request)
    try:
        identity = service.extract_identity(token)
    except OIDCClaimsError as exc:
        logger.info("auth callback invalid claims: %s", _safe_exc(exc))
        service.clear_transaction(request)
        return login_error_page(config, status_code=400)
    finally:
        # Never keep tokens or assertions around longer than this function.
        token = None  # type: ignore[assignment]

    role = compute_role(identity.groups, config.auth.oidc)
    if role == "conflict":
        logger.info("auth callback role_conflict subject=%s", identity.subject)
        try:
            await sessions.revoke_request_session(request)
            await sessions.revoke_subject_sessions(identity.subject)
        finally:
            service.clear_transaction(request)
        page: HTMLResponse = role_conflict_page(config)
        clear_session_cookie(page, config)
        return page
    if role == "none":
        logger.info("auth callback forbidden subject=%s", identity.subject)
        try:
            await sessions.revoke_request_session(request)
            await sessions.revoke_subject_sessions(identity.subject)
        finally:
            service.clear_transaction(request)
        page = forbidden_page(config)
        clear_session_cookie(page, config)
        return page

    try:
        target = validate_return_to(raw_return, config)
    except ApiError:
        target = config.server.default_return_to

    # Rotate: revoke any session previously bound to this browser before issuing
    # the new opaque session token.
    await sessions.revoke_request_session(request)
    ctx = await sessions.create_session(
        subject=identity.subject,
        username=identity.username,
        display_name=identity.display_name,
        email=identity.email,
        groups=identity.groups,
    )
    ctx.role = role
    service.clear_transaction(request)
    response = RedirectResponse(target, status_code=302)
    response.headers["Cache-Control"] = "no-store"
    set_session_cookie(response, ctx.token, config)
    logger.info("auth callback success subject=%s role=%s", identity.subject, role)
    return response


@router.get("/auth/session")
async def get_session(request: Request) -> Response:
    config: AppConfig = app_config(request)
    ctx = await require_authenticated(request)
    enforce_origin(request, config, unsafe=False)
    payload = session_manager(request).session_payload(ctx)
    from fastapi.responses import JSONResponse

    return JSONResponse(content=payload, headers={"Cache-Control": "no-store"})


@router.post("/auth/logout")
async def logout(request: Request) -> Response:
    config: AppConfig = app_config(request)
    sessions: SessionManager = session_manager(request)
    ctx = await sessions.get_optional(request)
    enforce_origin(request, config, unsafe=True)
    if ctx is not None:
        SessionManager.verify_csrf(request, ctx)
        await sessions.revoke_token_hash(ctx.token_hash)
    # Idempotent: local session is cleared even if it had already expired or was
    # revoked; no RP-initiated logout and no redirect are performed.
    response = Response(status_code=204)
    response.headers["Cache-Control"] = "no-store"
    clear_session_cookie(response, config)
    if ctx is not None:
        logger.info("auth logout subject=%s", ctx.subject)
    return response
