"""Configuration control-plane API."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ..auth.sessions import SessionManager
from ..config import AppConfig
from ..errors import ApiError
from ..security import enforce_origin
from ..services.config_store import Actor, config_envelope, etag_for, parse_if_match_header
from .deps import app_config, config_store, read_json_body, require_authenticated

router = APIRouter()


@router.get("/config")
async def get_config(request: Request) -> JSONResponse:
    config: AppConfig = app_config(request)
    ctx = await require_authenticated(request)
    enforce_origin(request, config, unsafe=False)
    snapshot = await config_store(request).get_snapshot()
    return JSONResponse(
        content=config_envelope(snapshot),
        headers={
            "ETag": etag_for(snapshot.revision),
            "Cache-Control": "no-store",
        },
    )


@router.put("/config")
async def put_config(request: Request) -> JSONResponse:
    config: AppConfig = app_config(request)
    ctx = await require_authenticated(request)
    enforce_origin(request, config, unsafe=True)
    SessionManager.verify_csrf(request, ctx)
    # Role/devmode checks happen before payload validation so that read-only
    # callers do not learn anything about the current configuration.
    if ctx.role != "writer" or not config.devmode:
        raise ApiError(403, "read_only", "Configuration is read-only for this account or deployment")
    expected_revision = parse_if_match_header(request.headers.get("if-match"))
    payload = await read_json_body(request, config.config.max_request_body_bytes)
    snapshot = await config_store(request).update(
        payload,
        expected_revision=expected_revision,
        full_replace=expected_revision is None,
        actor=Actor(sub=ctx.subject, name=ctx.actor_name),
    )
    return JSONResponse(
        content=config_envelope(snapshot),
        headers={
            "ETag": etag_for(snapshot.revision),
            "Cache-Control": "no-store",
        },
    )
