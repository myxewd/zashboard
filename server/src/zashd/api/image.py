"""Image proxy endpoint (GET /image?url=...)."""

from __future__ import annotations

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse, Response

from ..config import AppConfig
from ..errors import ApiError, error_payload
from ..security import enforce_origin
from ..services.image_proxy import ImageProxy, ImageProxyError
from .deps import app_config, require_authenticated, session_manager

router = APIRouter()


@router.get("/image")
async def get_image(request: Request, url: str | None = Query(default=None)) -> Response:
    config: AppConfig = app_config(request)
    ctx = await require_authenticated(request)
    enforce_origin(request, config, unsafe=False)
    if not config.image_proxy.enabled:
        raise ApiError(404, "image_proxy_disabled", "The image proxy is disabled")
    if url is None or not url.strip():
        raise ApiError(400, "invalid_url", "url query parameter is required")
    proxy: ImageProxy = request.app.state.image_proxy
    try:
        result = await proxy.fetch(url, session_key=ctx.token_hash.hex())
    except ImageProxyError as exc:
        raise ApiError(exc.status_code, exc.code, exc.message, headers=exc.headers) from exc
    headers = {
        "Content-Type": result.content_type,
        "Content-Length": str(len(result.data)),
        "Cache-Control": f"private, max-age={result.max_age}",
        "X-Content-Type-Options": "nosniff",
        "Cross-Origin-Resource-Policy": "same-origin",
        "Content-Disposition": "inline",
    }
    if result.svg:
        headers["Content-Security-Policy"] = "sandbox; default-src 'none'; style-src 'unsafe-inline'"
    return Response(content=result.data, status_code=200, headers=headers)


@router.api_route("/image", methods=["HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"])
async def image_method_not_allowed(request: Request) -> Response:
    return JSONResponse(
        status_code=405,
        content=error_payload("method_not_allowed", "Only GET is supported for the image proxy"),
        headers={"Cache-Control": "no-store", "Allow": "GET"},
    )
