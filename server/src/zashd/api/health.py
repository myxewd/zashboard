"""Liveness and readiness endpoints."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ..db import check_database
from ..errors import error_response

logger = logging.getLogger("zashd.health")
router = APIRouter()


@router.get("/healthz")
async def healthz() -> JSONResponse:
    return JSONResponse(content={"status": "ok"}, headers={"Cache-Control": "no-store"})


@router.get("/readyz")
async def readyz(request: Request) -> JSONResponse:
    try:
        await check_database(request.app.state.engine)
    except Exception as exc:
        logger.warning("readiness check failed: %s", type(exc).__name__)
        return error_response(503, "not_ready", "Database is not ready")
    return JSONResponse(content={"status": "ready"}, headers={"Cache-Control": "no-store"})
