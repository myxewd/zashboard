"""ASGI middleware: CORS preflight/headers, security headers, request IDs and access logs."""

from __future__ import annotations

import json
import logging
import secrets
import time
from typing import Any, Awaitable, Callable

from starlette.datastructures import MutableHeaders

from .config import AppConfig
from .errors import error_payload
from .security import origin_allowed

logger = logging.getLogger("zashd.http")
ALLOWED_CORS_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
ALLOWED_CORS_HEADERS = ("accept", "content-type", "x-zashd-csrf", "if-match")
EXPOSE_HEADERS = "ETag, X-Request-ID"


class ZashdHTTPMiddleware:
    def __init__(self, app: Callable[..., Awaitable[None]], config: AppConfig) -> None:
        self.app = app
        self.config = config

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        method = (scope.get("method") or "").upper()
        # ASGI servers normally set raw_headers; in-process ASGI transports may
        # only populate headers, so fall back to it.
        raw_pairs = scope.get("raw_headers") or scope.get("headers") or []
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in raw_pairs}
        origin = headers.get("origin")
        allowed_origin = origin if origin and origin != "null" and origin_allowed(origin, self.config) else None
        if method == "OPTIONS" and headers.get("access-control-request-method"):
            await self._handle_preflight(scope, receive, send, origin, allowed_origin, headers)
            return

        request_id = secrets.token_hex(8)
        state = scope.setdefault("state", {})
        state["request_id"] = request_id
        start = time.perf_counter()
        path = scope.get("path", "")
        status_code = 0

        async def send_wrapper(message: dict[str, Any]) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                resp_headers = MutableHeaders(raw=message.setdefault("headers", []))
                resp_headers.setdefault("X-Request-ID", request_id)
                resp_headers.setdefault("X-Content-Type-Options", "nosniff")
                resp_headers.setdefault("Referrer-Policy", "no-referrer")
                if path != "/image":
                    resp_headers.setdefault("Cache-Control", "no-store")
                if allowed_origin:
                    resp_headers["Access-Control-Allow-Origin"] = allowed_origin
                    resp_headers["Access-Control-Allow-Credentials"] = "true"
                    resp_headers["Access-Control-Expose-Headers"] = EXPOSE_HEADERS
                    resp_headers.add_vary_header("Origin")
                message["headers"] = resp_headers.raw
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                duration_ms = round((time.perf_counter() - start) * 1000, 2)
                logger.info(
                    "http_request",
                    extra={
                        "request_id": request_id,
                        "method": method,
                        "path": path,
                        "status": status_code,
                        "duration_ms": duration_ms,
                    },
                )

        await self.app(scope, receive, send_wrapper)

    async def _handle_preflight(
        self,
        scope: dict[str, Any],
        receive: Any,
        send: Any,
        origin: str | None,
        allowed_origin: str | None,
        headers: dict[str, str],
    ) -> None:
        request_id = secrets.token_hex(8)
        requested_method = (headers.get("access-control-request-method") or "").upper()
        requested_headers_raw = headers.get("access-control-request-headers") or ""
        requested_headers = [h.strip().lower() for h in requested_headers_raw.split(",") if h.strip()]
        valid = (
            allowed_origin is not None
            and requested_method in ALLOWED_CORS_METHODS
            and all(h in ALLOWED_CORS_HEADERS for h in requested_headers)
        )
        if not valid:
            body = json.dumps(error_payload("csrf_failed", "CORS preflight is not allowed")).encode("utf-8")
            status = 403
            resp_headers = {
                "content-type": "application/json",
                "cache-control": "no-store",
                "x-request-id": request_id,
                "x-content-type-options": "nosniff",
                "vary": "Origin",
                "content-length": str(len(body)),
            }
            await send({"type": "http.response.start", "status": status, "headers": [(k.encode("latin-1"), v.encode("latin-1")) for k, v in resp_headers.items()]})
            await send({"type": "http.response.body", "body": body})
            logger.info("http_preflight_rejected", extra={"request_id": request_id, "path": scope.get("path", "")})
            return
        assert allowed_origin is not None
        resp_headers = {
            "access-control-allow-origin": allowed_origin,
            "access-control-allow-credentials": "true",
            "access-control-allow-methods": ", ".join(ALLOWED_CORS_METHODS),
            "access-control-allow-headers": ", ".join(h.title() for h in ALLOWED_CORS_HEADERS),
            "access-control-max-age": "600",
            "access-control-expose-headers": EXPOSE_HEADERS,
            "vary": "Origin",
            "cache-control": "no-store",
            "x-request-id": request_id,
            "x-content-type-options": "nosniff",
            "content-length": "0",
        }
        await send({"type": "http.response.start", "status": 204, "headers": [(k.encode("latin-1"), v.encode("latin-1")) for k, v in resp_headers.items()]})
        await send({"type": "http.response.body", "body": b""})
