"""Mihomo reverse proxy API (HTTP + WebSocket)."""

from __future__ import annotations

import asyncio
import inspect
import logging
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response
from starlette.websockets import WebSocketState
from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import ConnectionClosed, InvalidStatus, PayloadTooBig, WebSocketException

from ..auth.oidc import OIDCError
from ..auth.sessions import SessionContext, SessionManager
from ..config import AppConfig
from ..db import ensure_utc, utcnow
from ..errors import ApiError, error_payload
from ..security import enforce_origin, origin_allowed, safe_method
from ..services.proxy import (
    ALLOWED_METHODS,
    ProxyService,
    ProxyTarget,
    ProxyTargetError,
    build_upstream_url,
    resolve_proxy_target,
    strip_query_param,
    validate_raw_clash_path,
    validate_raw_query,
)
from .deps import app_config, config_store, session_manager

logger = logging.getLogger("zashd.proxy")
router = APIRouter()

WS_CLOSE_UNAUTHENTICATED = 4401
WS_CLOSE_FORBIDDEN = 4403
WS_CLOSE_UPSTREAM = 4503


def _raw_path(scope: dict[str, Any], fallback: str) -> bytes:
    raw = scope.get("raw_path")
    if isinstance(raw, (bytes, bytearray)) and raw:
        return bytes(raw)
    return fallback.encode("latin-1")


def _raw_query(scope: dict[str, Any]) -> bytes:
    raw = scope.get("query_string", b"")
    return bytes(raw) if isinstance(raw, (bytes, bytearray)) else b""


async def _prepare_http(request: Request) -> tuple[AppConfig, SessionContext]:
    config: AppConfig = app_config(request)
    sessions: SessionManager = session_manager(request)
    ctx = await sessions.require_authenticated(request)
    method = request.method.upper()
    is_unsafe = not safe_method(method)
    enforce_origin(request, config, unsafe=is_unsafe, clash=True)
    if is_unsafe:
        SessionManager.verify_csrf(request, ctx)
        if ctx.role != "writer":
            raise ApiError(403, "read_only", "Read-only accounts cannot change mihomo state")
    return config, ctx


async def _handle_http(request: Request) -> Response:
    config, ctx = await _prepare_http(request)
    if request.method.upper() not in ALLOWED_METHODS:
        raise ApiError(405, "method_not_allowed", "Method not allowed for the mihomo proxy")
    raw_suffix = validate_raw_clash_path(_raw_path(request.scope, request.url.path))
    raw_query = validate_raw_query(_raw_query(request.scope))
    store = config_store(request)
    try:
        target: ProxyTarget = await resolve_proxy_target(config, store)
    except ProxyTargetError as exc:
        raise ApiError(exc.status_code, exc.code, exc.message) from exc
    service: ProxyService = request.app.state.proxy_service
    return await service.proxy_http(request, raw_suffix=raw_suffix, raw_query=raw_query, target=target)


@router.api_route("/clash", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def clash_root(request: Request) -> Response:
    return await _handle_http(request)


@router.api_route("/clash/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def clash_proxy(request: Request, path: str = "") -> Response:
    return await _handle_http(request)


@router.api_route("/clash", methods=["HEAD", "OPTIONS", "TRACE", "CONNECT"])
@router.api_route("/clash/{path:path}", methods=["HEAD", "OPTIONS", "TRACE", "CONNECT"])
async def clash_method_not_allowed(request: Request, path: str = "") -> Response:
    return JSONResponse(
        status_code=405,
        content=error_payload("method_not_allowed", "Method not allowed for the mihomo proxy"),
        headers={"Cache-Control": "no-store", "Allow": "GET, POST, PUT, PATCH, DELETE"},
    )


def _ws_close_code(code: int | None) -> int:
    if code in (1000, 1001, 1002, 1003, 1007, 1008, 1009, 1010, 1011, 1012, 1013, 1014):
        return code
    if code is not None and 3000 <= code <= 4999:
        return code
    return 1011


def _ws_reason(reason: str | None) -> str:
    raw = reason or ""
    return raw[:120]


async def _ws_deny(
    websocket: WebSocket,
    *,
    status_code: int,
    code: str,
    message: str,
    close_code: int,
) -> None:
    """Reject a WebSocket handshake with an HTTP denial response when supported,
    otherwise close before accept with a clear application close code."""
    payload = error_payload(code, message)
    try:
        extensions = websocket.scope.get("extensions") or {}
        if "websocket.http.response" in extensions:
            await websocket.send_denial_response(
                JSONResponse(status_code=status_code, content=payload, headers={"Cache-Control": "no-store"})
            )
            return
    except Exception:
        pass
    try:
        await websocket.close(code=close_code, reason=_ws_reason(message))
    except Exception:
        pass


async def _close_websocket(websocket: WebSocket, code: int, reason: str = "") -> None:
    try:
        if websocket.application_state != WebSocketState.DISCONNECTED:
            await websocket.close(code=_ws_close_code(code), reason=_ws_reason(reason))
    except Exception:
        pass


def _ws_connect_kwargs(config: AppConfig, token: str) -> dict[str, Any]:
    sig = inspect.signature(ws_connect)
    params = sig.parameters
    headers_key = "additional_headers" if "additional_headers" in params else "extra_headers"
    kwargs: dict[str, Any] = {
        headers_key: {"Authorization": f"Bearer {token}"},
        "open_timeout": config.proxy.ws_open_timeout_seconds,
        "ping_interval": 20,
        "ping_timeout": 20,
        "close_timeout": 5,
        "max_size": config.proxy.ws_max_message_bytes,
        "max_queue": 32,
        "compression": None,
    }
    if "proxy" in params:
        kwargs["proxy"] = None
    return kwargs


@router.websocket("/clash")
@router.websocket("/clash/{path:path}")
async def clash_websocket(websocket: WebSocket, path: str = "") -> None:
    config: AppConfig = app_config(websocket)
    sessions: SessionManager = session_manager(websocket)
    store = config_store(websocket)

    ctx = await sessions.get_optional(websocket)  # type: ignore[arg-type]
    if ctx is None:
        await _ws_deny(
            websocket,
            status_code=401,
            code="unauthenticated",
            message="Authentication required",
            close_code=WS_CLOSE_UNAUTHENTICATED,
        )
        return

    origin = websocket.headers.get("origin")
    if not origin_allowed(origin, config):
        await _ws_deny(
            websocket,
            status_code=403,
            code="csrf_failed",
            message="Origin is not allowed",
            close_code=WS_CLOSE_FORBIDDEN,
        )
        return

    try:
        ctx = await sessions.enforce_role(ctx)
    except ApiError as exc:
        await _ws_deny(
            websocket,
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            close_code=WS_CLOSE_FORBIDDEN,
        )
        return

    try:
        raw_suffix = validate_raw_clash_path(_raw_path(websocket.scope, websocket.url.path))
        raw_query = strip_query_param(validate_raw_query(_raw_query(websocket.scope)), "token")
    except ApiError as exc:
        await _ws_deny(
            websocket,
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            close_code=WS_CLOSE_FORBIDDEN,
        )
        return

    try:
        target = await resolve_proxy_target(config, store)
    except ProxyTargetError as exc:
        await _ws_deny(
            websocket,
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            close_code=WS_CLOSE_UPSTREAM,
        )
        return

    http_url = build_upstream_url(target, raw_suffix, raw_query)
    if http_url.startswith("https://"):
        ws_url = "wss://" + http_url[len("https://"):]
    elif http_url.startswith("http://"):
        ws_url = "ws://" + http_url[len("http://"):]
    else:  # pragma: no cover - target validation guarantees http(s)
        await _ws_deny(
            websocket,
            status_code=503,
            code="proxy_not_configured",
            message="Invalid upstream URL",
            close_code=WS_CLOSE_UPSTREAM,
        )
        return

    start = utcnow()
    max_lifetime = timedelta(seconds=config.proxy.ws_max_lifetime_seconds)
    hard_deadline = start + max_lifetime
    if ctx.expires_at is not None:
        hard_deadline = min(hard_deadline, ensure_utc(ctx.expires_at) or hard_deadline)
    if ctx.absolute_expires is not None:
        hard_deadline = min(hard_deadline, ensure_utc(ctx.absolute_expires) or hard_deadline)

    connect_kwargs = _ws_connect_kwargs(config, target.token)
    try:
        async with ws_connect(ws_url, **connect_kwargs) as upstream:
            try:
                await websocket.accept()
            except WebSocketDisconnect:
                return
            await _relay_websocket(
                websocket,
                upstream,
                config=config,
                sessions=sessions,
                hard_deadline=hard_deadline,
                subject=ctx.subject,
                path_label=path,
            )
    except InvalidStatus as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status in (401, 403):
            await _ws_deny(
                websocket,
                status_code=503,
                code="proxy_token_rejected",
                message="The configured mihomo token was rejected by mihomo",
                close_code=WS_CLOSE_UPSTREAM,
            )
        else:
            await _ws_deny(
                websocket,
                status_code=502,
                code="proxy_upstream_unreachable",
                message="The mihomo upstream rejected the WebSocket handshake",
                close_code=WS_CLOSE_UPSTREAM,
            )
    except (TimeoutError, asyncio.TimeoutError):
        await _ws_deny(
            websocket,
            status_code=504,
            code="proxy_upstream_timeout",
            message="The mihomo upstream timed out",
            close_code=WS_CLOSE_UPSTREAM,
        )
    except (OSError, WebSocketException, ConnectionClosed) as exc:
        logger.warning("proxy websocket upstream failure: %s", type(exc).__name__)
        await _ws_deny(
            websocket,
            status_code=502,
            code="proxy_upstream_unreachable",
            message="The mihomo upstream is unreachable",
            close_code=WS_CLOSE_UPSTREAM,
        )
    except WebSocketDisconnect:
        return
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("proxy websocket unexpected failure: %s", type(exc).__name__)
        await _close_websocket(websocket, 1011, "upstream error")


async def _relay_websocket(
    websocket: WebSocket,
    upstream: Any,
    *,
    config: AppConfig,
    sessions: SessionManager,
    hard_deadline: Any,
    subject: str,
    path_label: str,
) -> None:
    ws_max = config.proxy.ws_max_message_bytes
    interval = config.proxy.ws_check_interval_seconds

    async def client_to_upstream() -> tuple[str, int, str]:
        try:
            while True:
                message = await websocket.receive()
                if message["type"] == "websocket.disconnect":
                    return ("client", int(message.get("code") or 1000), str(message.get("reason") or ""))
                text = message.get("text")
                data = message.get("bytes")
                if text is not None:
                    if len(text.encode("utf-8", errors="replace")) > ws_max:
                        return ("too_big", 1009, "message too large")
                    await upstream.send(text)
                elif data is not None:
                    if len(data) > ws_max:
                        return ("too_big", 1009, "message too large")
                    await upstream.send(data)
        except WebSocketDisconnect as exc:
            return ("client", int(getattr(exc, "code", 1000) or 1000), "")
        except PayloadTooBig:
            return ("too_big", 1009, "message too large")
        except ConnectionClosed:
            return ("upstream_closed", 1000, "")
        except Exception as exc:  # pragma: no cover - defensive
            logger.info("proxy websocket client relay ended: %s", type(exc).__name__)
            return ("error", 1011, "")

    async def upstream_to_client() -> tuple[str, int, str]:
        try:
            async for message in upstream:
                if isinstance(message, str):
                    if len(message.encode("utf-8", errors="replace")) > ws_max:
                        return ("too_big", 1009, "message too large")
                    await websocket.send_text(message)
                else:
                    if len(message) > ws_max:
                        return ("too_big", 1009, "message too large")
                    await websocket.send_bytes(message)
            return ("upstream", _ws_close_code(getattr(upstream, "close_code", 1000)), str(getattr(upstream, "close_reason", "") or ""))
        except PayloadTooBig:
            return ("too_big", 1009, "message too large")
        except ConnectionClosed as exc:
            code = getattr(exc, "code", None)
            return ("upstream", _ws_close_code(code if isinstance(code, int) else 1011), str(getattr(exc, "reason", "") or ""))
        except WebSocketDisconnect:
            return ("client", 1000, "")
        except Exception as exc:  # pragma: no cover - defensive
            logger.info("proxy websocket upstream relay ended: %s", type(exc).__name__)
            return ("error", 1011, "")

    async def watcher() -> tuple[str, int, str]:
        try:
            while True:
                now = utcnow()
                remaining = (hard_deadline - now).total_seconds()
                if remaining <= 0:
                    return ("watch", WS_CLOSE_UNAUTHENTICATED, "session or connection lifetime expired")
                await asyncio.sleep(min(interval, remaining))
                now = utcnow()
                if now >= hard_deadline:
                    return ("watch", WS_CLOSE_UNAUTHENTICATED, "session or connection lifetime expired")
                fresh = await sessions.get_optional(websocket)  # type: ignore[arg-type]
                if fresh is None:
                    return ("watch", WS_CLOSE_UNAUTHENTICATED, "session expired or revoked")
                try:
                    await sessions.enforce_role(fresh)
                except ApiError as exc:
                    if exc.code in ("role_conflict", "forbidden"):
                        return ("watch", WS_CLOSE_FORBIDDEN, exc.message)
                    return ("watch", WS_CLOSE_UNAUTHENTICATED, "session expired")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("proxy websocket watcher failed: %s", type(exc).__name__)
            return ("watch", WS_CLOSE_UNAUTHENTICATED, "session check failed")

    tasks = {
        asyncio.create_task(client_to_upstream(), name="ws-client"),
        asyncio.create_task(upstream_to_client(), name="ws-upstream"),
        asyncio.create_task(watcher(), name="ws-watch"),
    }
    done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    results = []
    for task in done:
        try:
            results.append(task.result())
        except Exception:  # pragma: no cover - defensive
            results.append(("error", 1011, ""))
    source_priority = {"watch": 0, "upstream": 1, "client": 2, "too_big": 1, "error": 1, "upstream_closed": 1}
    results.sort(key=lambda item: source_priority.get(item[0], 5))
    source, code, reason = results[0]
    logger.info(
        "proxy websocket closed source=%s code=%s subject=%s path_present=%s",
        source,
        code,
        subject,
        bool(path_label),
    )
    # Tell upstream we are done before closing the browser socket.
    try:
        await upstream.close(code=1000, reason="client closed")
    except Exception:
        pass
    if source == "client":
        # Browser initiated close; closing again is unnecessary but harmless.
        return
    if source == "too_big":
        await _close_websocket(websocket, 1009, "message too large")
        return
    await _close_websocket(websocket, _ws_close_code(code), reason)
