"""Shared FastAPI dependencies and request helpers."""

from __future__ import annotations

import json
from typing import Any

from fastapi import Request

from ..auth.oidc import OIDCService
from ..auth.sessions import SessionContext, SessionManager
from ..config import AppConfig
from ..errors import ApiError
from ..services.config_store import ConfigStore


def app_config(request: Request) -> AppConfig:
    return request.app.state.config


def session_manager(request: Request) -> SessionManager:
    return request.app.state.sessions


def config_store(request: Request) -> ConfigStore:
    return request.app.state.config_store


def oidc_service(request: Request) -> OIDCService:
    return request.app.state.oidc


async def require_authenticated(request: Request) -> SessionContext:
    return await request.app.state.sessions.require_authenticated(request)


async def read_body_limited(request: Request, max_bytes: int) -> bytes:
    """Read the request body with a hard limit; raises 413 when exceeded."""
    length_header = request.headers.get("content-length")
    if length_header:
        try:
            declared = int(length_header)
        except ValueError:
            declared = None
        if declared is not None and declared > max_bytes:
            raise ApiError(413, "payload_too_large", "Request body is too large")
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        total += len(chunk)
        if total > max_bytes:
            raise ApiError(413, "payload_too_large", "Request body is too large")
        chunks.append(chunk)
    return b"".join(chunks)


async def read_json_body(request: Request, max_bytes: int) -> Any:
    content_type = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if content_type and content_type not in ("application/json",):
        raise ApiError(415, "unsupported_media_type", "Content-Type must be application/json")
    raw = await read_body_limited(request, max_bytes)
    if not raw:
        raise ApiError(400, "invalid_json", "Request body is empty")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ApiError(400, "invalid_json", "Request body is not valid JSON") from exc
