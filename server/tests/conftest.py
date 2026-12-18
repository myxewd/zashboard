"""Shared pytest fixtures/helpers for zashd tests (offline: fake OIDC, SQLite)."""

from __future__ import annotations

import copy
import tempfile
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from fake_oidc import FakeOIDC
from zashd.app import close_app, create_app
from zashd.config import AppConfig, config_from_dict
from zashd.db import create_engine, init_db
from zashd.services.config_store import Actor
from zashd.services.image_proxy import ImageProxy


def deep_merge(base: dict[str, Any], override: dict[str, Any] | None) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def base_config_dict(tmp_path: Path, idp: FakeOIDC, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    db_path = (tmp_path / "zashd-test.db").as_posix()
    base: dict[str, Any] = {
        "devmode": True,
        "server": {
            "listen": "127.0.0.1:8787",
            "public-url": "https://testserver/api",
            "allowed-origins": ["https://testserver"],
            "cookie-path": "/api",
        },
        "database": {"url": f"sqlite+aiosqlite:///{db_path}"},
        "session": {
            "ttl-seconds": 3600,
            "idle-seconds": 3600,
            "cookie-name": "__Secure-zashd_session",
            "cookie-secure": True,
            "cookie-same-site": "lax",
        },
        "auth": {
            "oidc": {
                "issuer": idp.issuer,
                "discovery-url": idp.issuer + "/.well-known/openid-configuration",
                "client-id": "zashboard",
                "client-secret": "test-secret",
                "allowed-grp": ["/allowed"],
                "readonly-grp": ["/readonly"],
                "groups-claim": "groups",
                "redirect-url": "https://testserver/api/auth/callback",
                "leeway-seconds": 60,
            }
        },
        "proxy": {
            "connect-timeout-seconds": 1.0,
            "read-timeout-seconds": 5.0,
            "ws-check-interval-seconds": 0.2,
            "ws-open-timeout-seconds": 2.0,
        },
        "image-proxy": {
            "enabled": True,
            "mode": "public",
            "cache-dir": None,
            "allow-http": False,
            "timeout-seconds": 5.0,
        },
        "config": {"max-request-body-bytes": 2621440},
        "logging": {"level": "warning", "format": "json"},
    }
    return deep_merge(base, overrides)


class PrefixStripMiddleware:
    """Emulate Caddy's handle_path /api/* in tests (also strips WS raw paths)."""

    def __init__(self, app: Any, prefix: str = "/api") -> None:
        self.app = app
        self.prefix = prefix

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] in ("http", "websocket") and self.prefix:
            path = scope.get("path", "")
            raw = scope.get("raw_path", b"")
            if path == self.prefix or path.startswith(self.prefix + "/"):
                scope["path"] = path[len(self.prefix):] or "/"
                if raw.startswith(self.prefix.encode("latin-1")):
                    scope["raw_path"] = raw[len(self.prefix):] or b"/"
        await self.app(scope, receive, send)


@dataclass
class Harness:
    app: FastAPI
    client: httpx.AsyncClient
    config: AppConfig
    idp: FakeOIDC
    tmp_path: Path
    engine: Any

    async def request(
        self,
        method: str,
        path: str,
        *,
        csrf: bool | str = True,
        origin: str | None = "https://testserver",
        headers: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        h = dict(headers or {})
        if origin is not None:
            h.setdefault("Origin", origin)
        if csrf and method.upper() not in ("GET", "HEAD", "OPTIONS"):
            if isinstance(csrf, str):
                h.setdefault("X-Zashd-CSRF", csrf)
            else:
                # Convenience: only attach a CSRF token when a session exists.
                # Tests that assert missing CSRF on an authenticated session pass csrf=False.
                try:
                    h.setdefault("X-Zashd-CSRF", await self.csrf_token())
                except AssertionError:
                    pass
        return await self.client.request(method, "/api" + path, headers=h, **kwargs)

    async def csrf_token(self) -> str:
        r = await self.client.get("/api/auth/session")
        assert r.status_code == 200, r.text
        return r.json()["csrfToken"]

    async def session(self) -> httpx.Response:
        return await self.client.get("/api/auth/session")

    async def login(
        self,
        *,
        groups: list[str] | None = None,
        return_to: str | None = None,
        prompt: str | None = None,
        token_kwargs: dict[str, Any] | None = None,
    ) -> httpx.Response:
        params: dict[str, str] = {}
        if return_to is not None:
            params["return_to"] = return_to
        if prompt is not None:
            params["prompt"] = prompt
        r = await self.client.get("/api/auth/login", params=params)
        if r.status_code != 302:
            return r
        auth_url = r.headers["location"]
        callback = self.idp.authorize_callback(auth_url, groups=groups, **(token_kwargs or {}))
        u = urlsplit(callback)
        return await self.client.get(u.path + ("?" + u.query if u.query else ""))

    async def seed_config(
        self,
        *,
        settings: dict[str, str] | None = None,
        backends: list[dict[str, Any]] | None = None,
        active_uuid: str | None = None,
    ) -> None:
        payload = {
            "schemaVersion": 1,
            "settings": settings or {},
            "backends": backends or [],
            "activeUuid": active_uuid or "",
        }
        await self.app.state.config_store.update(
            payload,
            expected_revision=None,
            full_replace=True,
            actor=Actor(sub="seed", name="Seed"),
        )

    async def set_if_match(self, payload: dict[str, Any], *, if_match: str | None = None) -> httpx.Response:
        headers = {"If-Match": if_match} if if_match is not None else {}
        return await self.request("PUT", "/config", json=payload, headers=headers)


def make_backend(
    fake: Any = None,
    *,
    uuid: str = "backend-1",
    password: str = "secret-token",
    port: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    backend = {
        "uuid": uuid,
        "type": "clash",
        "protocol": "http",
        "host": "127.0.0.1",
        "port": str(port) if port is not None else (str(fake.port) if fake is not None else "9090"),
        "secondaryPath": "",
        "password": password,
        "label": "test-backend",
    }
    backend.update(extra)
    return backend


@asynccontextmanager
async def make_harness(
    tmp_path: Path,
    idp: FakeOIDC,
    *,
    overrides: dict[str, Any] | None = None,
    image_allow_private: bool = False,
    image_resolver: Any = None,
    image_transport: httpx.AsyncBaseTransport | None = None,
    image_proxy: ImageProxy | None = None,
    prefix: str = "/api",
):
    cfg = config_from_dict(base_config_dict(tmp_path, idp, overrides))
    engine = create_engine(cfg)
    await init_db(engine)
    if image_proxy is None:
        image_proxy = ImageProxy(
            cfg,
            resolver=image_resolver,
            transport=image_transport,
            allow_private_hosts=image_allow_private,
        )
    app = create_app(cfg, engine=engine, image_proxy=image_proxy)
    wrapped: Any = PrefixStripMiddleware(app, prefix) if prefix else app
    transport = httpx.ASGITransport(app=wrapped)
    async with httpx.AsyncClient(transport=transport, base_url="https://testserver", follow_redirects=False) as client:
        yield Harness(app=app, client=client, config=cfg, idp=idp, tmp_path=tmp_path, engine=engine)
    await close_app(app)


@pytest.fixture
def fake_idp():
    idp = FakeOIDC()
    try:
        yield idp
    finally:
        idp.close()


@pytest_asyncio.fixture
async def harness(tmp_path, fake_idp):
    async with make_harness(tmp_path, fake_idp, overrides={"devmode": True}) as h:
        yield h
