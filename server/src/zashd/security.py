"""Request-origin, return_to and other request-level security helpers."""

from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import Request

from .config import AppConfig, normalize_origin, origin_of_url
from .errors import ApiError

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _normalize_incoming_origin(value: str) -> str | None:
    try:
        return normalize_origin(value)
    except ValueError:
        return None


def allowed_origin_set(config: AppConfig) -> set[str]:
    return set(config.allowed_origins)


def origin_allowed(origin: str | None, config: AppConfig) -> bool:
    if not origin:
        return False
    raw = origin.strip()
    if raw == "null":
        return False
    normalized = _normalize_incoming_origin(raw)
    return normalized is not None and normalized in allowed_origin_set(config)


def referer_origin(referer: str | None) -> str | None:
    if not referer:
        return None
    try:
        return origin_of_url(referer.strip())
    except ValueError:
        return None


def enforce_origin(
    request: Request,
    config: AppConfig,
    *,
    unsafe: bool,
    clash: bool = False,
) -> None:
    """Validate Origin/Referer and (for /clash) Fetch Metadata.

    Ordering: this runs after session authentication and before CSRF/role checks
    where applicable, so unauthenticated requests still get 401. Raises
    ApiError(403, "csrf_failed", ...) on failure.
    """
    headers = request.headers
    origin = headers.get("origin")
    sec_fetch_site = (headers.get("sec-fetch-site") or "").strip().lower()
    referer = headers.get("referer")

    if clash and sec_fetch_site == "cross-site":
        raise ApiError(403, "csrf_failed", "Cross-site requests are not allowed")

    if origin is not None:
        if not origin_allowed(origin, config):
            raise ApiError(403, "csrf_failed", "Origin is not allowed")
    elif unsafe:
        if referer is not None:
            ref_origin = referer_origin(referer)
            if ref_origin is None or ref_origin not in allowed_origin_set(config):
                raise ApiError(403, "csrf_failed", "Referer origin is not allowed")
        elif sec_fetch_site == "cross-site":
            raise ApiError(403, "csrf_failed", "Cross-site requests are not allowed")

    if unsafe and referer is not None and origin is not None:
        # When both are present, both must belong to allowed origins.
        ref_origin = referer_origin(referer)
        if ref_origin is None or ref_origin not in allowed_origin_set(config):
            raise ApiError(403, "csrf_failed", "Referer origin is not allowed")


def safe_method(method: str) -> bool:
    return method.upper() in SAFE_METHODS


def validate_return_to(value: str | None, config: AppConfig) -> str:
    """Validate a login return target.

    Accepts an http(s) absolute URL whose origin is in allowed-origins, or a
    site-relative absolute path (starting with a single '/'). Rejects scheme
    relative, backslashes, control chars, credentials and disallowed origins.
    """
    if value is None or value == "":
        return config.server.default_return_to
    if len(value) > 4096:
        raise ApiError(400, "invalid_return_to", "return_to is too long")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value) or "\\" in value:
        raise ApiError(400, "invalid_return_to", "return_to contains forbidden characters")
    raw = value.strip()
    if not raw:
        return config.server.default_return_to
    if raw.startswith("//"):
        raise ApiError(400, "invalid_return_to", "return_to must not be scheme-relative")
    if raw.startswith("/"):
        return raw
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https"):
        raise ApiError(400, "invalid_return_to", "return_to must be an http(s) URL or a relative path")
    if parts.username is not None or parts.password is not None:
        raise ApiError(400, "invalid_return_to", "return_to must not contain credentials")
    try:
        origin = origin_of_url(raw)
    except ValueError as exc:
        raise ApiError(400, "invalid_return_to", "return_to is not a valid URL") from exc
    if origin not in allowed_origin_set(config):
        raise ApiError(400, "invalid_return_to", "return_to origin is not allowed")
    return raw


def external_url(config: AppConfig, internal_path: str) -> str:
    """Build a browser-visible URL for an internal zashd route."""
    path = internal_path if internal_path.startswith("/") else "/" + internal_path
    return config.server.public_url.rstrip("/") + path
