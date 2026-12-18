"""mihomo upstream resolution, raw path handling and streaming HTTP proxy."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, AsyncIterator
from urllib.parse import unquote_to_bytes, urlsplit

import httpx
from fastapi import Request
from starlette.requests import ClientDisconnect
from starlette.responses import Response, StreamingResponse

from ..config import AppConfig, validate_http_url
from ..errors import ApiError, error_response
from .config_store import ConfigStore

logger = logging.getLogger("zashd.proxy")

ALLOWED_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)
# Never forward these from the browser to mihomo.
REQUEST_STRIP = HOP_BY_HOP | {
    "host",
    "authorization",
    "cookie",
    "origin",
    "referer",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-forwarded-prefix",
    "x-zashd-csrf",
    "sec-fetch-site",
    "sec-fetch-mode",
    "sec-fetch-dest",
    "sec-fetch-user",
    "if-match",
    "content-length",
    "accept-encoding",
}
REQUEST_PASSTHROUGH = frozenset(
    {
        "accept",
        "content-type",
        "user-agent",
        "if-none-match",
        "if-modified-since",
        "if-unmodified-since",
        "range",
        "if-range",
    }
)
RESPONSE_STRIP = HOP_BY_HOP | {
    "set-cookie",
    "www-authenticate",
    "content-length",
    "content-encoding",
    "proxy-authenticate",
    "server",
    "date",
}


class ProxyTargetError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


class ProxyBodyTooLarge(Exception):
    pass


@dataclass
class ProxyTarget:
    base_url: str
    token: str
    backend_uuid: str | None = None


def _validate_host_for_target(host: Any) -> str:
    if not isinstance(host, str) or not host.strip():
        raise ProxyTargetError(503, "proxy_not_configured", "Active backend has an invalid host")
    raw = host.strip()
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        raise ProxyTargetError(503, "proxy_not_configured", "Active backend has an invalid host")
    if any(ch in raw for ch in "/\\?#@ ") and not raw.startswith("["):
        raise ProxyTargetError(503, "proxy_not_configured", "Active backend has an invalid host")
    return raw


def _validate_port_for_target(port: Any) -> str:
    if not isinstance(port, str) or not port.isdigit():
        raise ProxyTargetError(503, "proxy_not_configured", "Active backend has an invalid port")
    number = int(port)
    if not (1 <= number <= 65535):
        raise ProxyTargetError(503, "proxy_not_configured", "Active backend has an invalid port")
    return port


def build_backend_base_url(backend: dict[str, Any]) -> str:
    protocol = backend.get("protocol")
    if protocol not in ("http", "https"):
        raise ProxyTargetError(503, "proxy_not_configured", "Active backend has an invalid protocol")
    host = _validate_host_for_target(backend.get("host"))
    port = _validate_port_for_target(backend.get("port"))
    secondary = backend.get("secondaryPath") or ""
    if not isinstance(secondary, str):
        raise ProxyTargetError(503, "proxy_not_configured", "Active backend has an invalid secondaryPath")
    if secondary:
        if not secondary.startswith("/") or "?" in secondary or "#" in secondary or "\\" in secondary:
            raise ProxyTargetError(503, "proxy_not_configured", "Active backend has an invalid secondaryPath")
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in secondary):
            raise ProxyTargetError(503, "proxy_not_configured", "Active backend has an invalid secondaryPath")
    host_part = host
    if ":" in host and not host.startswith("["):
        host_part = f"[{host}]"
    base = f"{protocol}://{host_part}:{port}{secondary}"
    try:
        validate_http_url(base, allow_path=True, allow_query=False, allow_fragment=False, field="upstream")
    except ValueError as exc:
        raise ProxyTargetError(503, "proxy_not_configured", "Active backend upstream URL is invalid") from exc
    return base.rstrip("/")


async def resolve_proxy_target(config: AppConfig, store: ConfigStore) -> ProxyTarget:
    snapshot = await store.get_snapshot()
    active_uuid = snapshot.active_uuid
    active: dict[str, Any] | None = None
    if active_uuid:
        for backend in snapshot.backends:
            if isinstance(backend, dict) and backend.get("uuid") == active_uuid:
                active = backend
                break
    if active is None:
        raise ProxyTargetError(503, "proxy_not_configured", "No active mihomo backend is configured")
    btype = active.get("type")
    if btype == "dae":
        raise ProxyTargetError(503, "proxy_backend_unsupported", "The active backend is dae, which is not supported in URL mode")
    if btype != "clash":
        raise ProxyTargetError(503, "proxy_not_configured", "The active backend is not a supported mihomo backend")
    token = active.get("password")
    if not isinstance(token, str) or token == "":
        raise ProxyTargetError(503, "proxy_token_missing", "The active mihomo backend has no token configured")
    if config.proxy.upstream_url:
        base = config.proxy.upstream_url.rstrip("/")
        try:
            validate_http_url(base, allow_path=True, allow_query=False, allow_fragment=False, field="proxy.upstream-url")
        except ValueError as exc:  # pragma: no cover - validated at config load
            raise ProxyTargetError(503, "proxy_not_configured", "proxy.upstream-url is invalid") from exc
    else:
        base = build_backend_base_url(active)
    return ProxyTarget(base_url=base, token=token, backend_uuid=active.get("uuid"))


def validate_raw_clash_path(raw_path: bytes) -> str:
    """Validate and return the raw (still percent-encoded) path suffix after /clash.

    Whole-segment . and .. (including fully percent-encoded forms) are rejected,
    as are backslashes, control characters and scheme-relative forms. Names that
    merely contain '..' inside a segment or contain %2F are preserved.
    """
    try:
        raw = raw_path.decode("latin-1")
    except UnicodeDecodeError:  # pragma: no cover - latin-1 decodes all bytes
        raise ApiError(400, "invalid_path", "Invalid request path")
    if raw == "/clash" or raw == "/clash/":
        return "/"
    if not raw.startswith("/clash/"):
        raise ApiError(400, "invalid_path", "Invalid proxy path")
    suffix = raw[len("/clash"):]
    if not suffix.startswith("/"):
        raise ApiError(400, "invalid_path", "Invalid proxy path")
    if suffix.startswith("//"):
        raise ApiError(400, "invalid_path", "Scheme-relative proxy paths are not allowed")
    if "\\" in suffix or "?" in suffix or "#" in suffix:
        raise ApiError(400, "invalid_path", "Invalid characters in proxy path")
    raw_bytes = suffix.encode("latin-1")
    if any(b < 0x20 or b == 0x7F for b in raw_bytes):
        raise ApiError(400, "invalid_path", "Control characters are not allowed in proxy paths")
    for segment in suffix.split("/"):
        if segment == "":
            continue
        try:
            decoded = unquote_to_bytes(segment)
        except Exception as exc:  # pragma: no cover - defensive
            raise ApiError(400, "invalid_path", "Invalid percent-encoding in proxy path") from exc
        if any(b < 0x20 or b == 0x7F for b in decoded):
            raise ApiError(400, "invalid_path", "Control characters are not allowed in proxy paths")
        if b"\\" in decoded:
            raise ApiError(400, "invalid_path", "Backslashes are not allowed in proxy paths")
        if decoded in (b".", b".."):
            raise ApiError(400, "invalid_path", "Dot path segments are not allowed in proxy paths")
    return suffix


def validate_raw_query(raw_query: bytes) -> str:
    try:
        raw = raw_query.decode("latin-1")
    except UnicodeDecodeError:  # pragma: no cover
        raise ApiError(400, "invalid_query", "Invalid query string")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        raise ApiError(400, "invalid_query", "Control characters are not allowed in the query string")
    # Also reject percent-encoded control characters to keep upstream request
    # targets well-formed (URLs in the query remain percent-encoded).
    for piece in raw.split("&"):
        if "=" in piece:
            key, value = piece.split("=", 1)
        else:
            key, value = piece, ""
        for part in (key, value):
            try:
                decoded = unquote_to_bytes(part)
            except Exception:  # pragma: no cover
                raise ApiError(400, "invalid_query", "Invalid percent-encoding in the query string")
            if any(b < 0x20 or b == 0x7F for b in decoded):
                raise ApiError(400, "invalid_query", "Control characters are not allowed in the query string")
    return raw


def strip_query_param(raw_query: str, name: str) -> str:
    """Remove all occurrences of a query parameter, preserving other raw pairs."""
    if not raw_query:
        return ""
    target = name.encode("ascii")
    kept: list[str] = []
    for piece in raw_query.split("&"):
        if piece == "":
            continue
        raw_key = piece.split("=", 1)[0]
        try:
            decoded_key = unquote_to_bytes(raw_key)
        except Exception:
            decoded_key = b""
        if decoded_key == target:
            continue
        kept.append(piece)
    return "&".join(kept)


def build_upstream_url(target: ProxyTarget, raw_suffix: str, raw_query: str) -> str:
    """Concatenate fixed upstream base with the raw path/query (never urljoin)."""
    suffix = raw_suffix if raw_suffix.startswith("/") else "/" + raw_suffix
    url = target.base_url.rstrip("/") + suffix
    if raw_query:
        url += "?" + raw_query
    return url


def _filter_request_headers(request: Request) -> dict[str, str]:
    headers: dict[str, str] = {}
    for name, value in request.headers.items():
        lower = name.lower()
        if lower in REQUEST_STRIP:
            continue
        if lower in REQUEST_PASSTHROUGH:
            headers[name] = value
    # Ask upstream for identity encoding; we decode any remaining compression
    # with httpx and strip content-encoding from the response.
    headers.setdefault("Accept-Encoding", "identity")
    return headers


def _filter_response_headers(upstream: httpx.Response) -> dict[str, str]:
    headers: dict[str, str] = {}
    for name, value in upstream.headers.items():
        lower = name.lower()
        if lower in RESPONSE_STRIP:
            continue
        if lower.startswith("access-control-"):
            continue
        headers[name] = value
    headers["Cache-Control"] = "no-store"
    return headers


class ProxyService:
    def __init__(self, config: AppConfig, store: ConfigStore) -> None:
        self.config = config
        self.store = store
        self._client = httpx.AsyncClient(
            timeout=None,
            follow_redirects=False,
            trust_env=False,
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=20),
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    def _timeout(self) -> httpx.Timeout:
        proxy = self.config.proxy
        return httpx.Timeout(
            connect=proxy.connect_timeout_seconds,
            read=proxy.read_timeout_seconds,
            write=proxy.read_timeout_seconds,
            pool=proxy.connect_timeout_seconds,
        )

    async def proxy_http(
        self,
        request: Request,
        *,
        raw_suffix: str,
        raw_query: str,
        target: ProxyTarget | None = None,
    ) -> Response:
        method = request.method.upper()
        if method not in ALLOWED_METHODS:
            raise ApiError(405, "method_not_allowed", "Method not allowed for the mihomo proxy")
        if target is None:
            target = await resolve_proxy_target(self.config, self.store)
        upstream_url = build_upstream_url(target, raw_suffix, raw_query)
        max_body = self.config.proxy.max_body_bytes
        length_header = request.headers.get("content-length")
        content_length: int | None = None
        if length_header is not None:
            try:
                content_length = int(length_header)
            except ValueError:
                raise ApiError(400, "invalid_content_length", "Invalid Content-Length header")
            if content_length < 0:
                raise ApiError(400, "invalid_content_length", "Invalid Content-Length header")
            if content_length > max_body:
                raise ApiError(413, "payload_too_large", "Request body is too large")

        headers = _filter_request_headers(request)
        headers["Authorization"] = f"Bearer {target.token}"

        body_content: Any = None
        transfer_encoding = (request.headers.get("transfer-encoding") or "").lower()
        has_body = method in ("POST", "PUT", "PATCH", "DELETE") and (
            (content_length is not None and content_length > 0)
            or "chunked" in transfer_encoding
        )
        if has_body:
            async def body_iter() -> AsyncIterator[bytes]:
                sent = 0
                try:
                    async for chunk in request.stream():
                        if not chunk:
                            continue
                        sent += len(chunk)
                        if sent > max_body:
                            raise ProxyBodyTooLarge()
                        yield chunk
                except ClientDisconnect as exc:
                    raise ProxyBodyTooLarge("client disconnected") from exc

            body_content = body_iter()

        upstream_request = self._client.build_request(
            method,
            upstream_url,
            headers=headers,
            content=body_content,
            timeout=self._timeout(),
        )
        try:
            upstream = await self._client.send(upstream_request, stream=True)
        except ProxyBodyTooLarge:
            raise ApiError(413, "payload_too_large", "Request body is too large")
        except httpx.TimeoutException as exc:
            logger.warning("proxy upstream timeout: %s", type(exc).__name__)
            raise ApiError(504, "proxy_upstream_timeout", "The mihomo upstream timed out")
        except httpx.HTTPError as exc:
            logger.warning("proxy upstream unreachable: %s", type(exc).__name__)
            raise ApiError(502, "proxy_upstream_unreachable", "The mihomo upstream is unreachable")
        except Exception as exc:
            if isinstance(exc, ProxyBodyTooLarge) or "ProxyBodyTooLarge" in type(exc).__name__:
                raise ApiError(413, "payload_too_large", "Request body is too large")
            logger.warning("proxy upstream error: %s", type(exc).__name__)
            raise ApiError(502, "proxy_upstream_unreachable", "The mihomo upstream is unreachable")

        if upstream.status_code in (401, 403):
            await upstream.aclose()
            logger.warning("proxy upstream rejected the configured token (status=%s)", upstream.status_code)
            raise ApiError(503, "proxy_token_rejected", "The configured mihomo token was rejected by mihomo")

        resp_headers = _filter_response_headers(upstream)

        if upstream.status_code in (204, 304):
            await upstream.aclose()
            return Response(content=b"", status_code=upstream.status_code, headers=resp_headers)

        async def stream_body() -> AsyncIterator[bytes]:
            try:
                async for chunk in upstream.aiter_bytes():
                    if chunk:
                        yield chunk
            except (httpx.HTTPError, asyncio.CancelledError):
                raise
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning("proxy upstream stream ended with error: %s", type(exc).__name__)
            finally:
                await upstream.aclose()

        return StreamingResponse(
            stream_body(),
            status_code=upstream.status_code,
            headers=resp_headers,
            media_type=None,
        )


def proxy_error_response(exc: ProxyTargetError) -> Response:
    return error_response(exc.status_code, exc.code, exc.message)
