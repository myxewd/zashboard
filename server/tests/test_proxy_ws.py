"""WebSocket proxy tests using Starlette/FastAPI TestClient (sync + real app)."""

from __future__ import annotations

import json
import socket
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine as sync_engine
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from starlette.testclient import WebSocketDenialResponse
from starlette.websockets import WebSocketDisconnect

from conftest import PrefixStripMiddleware, base_config_dict, make_backend
from fake_mihomo import FakeMihomoWS
from fake_oidc import FakeOIDC
from zashd.app import create_app
from zashd.config import AppConfig, config_from_dict
from zashd.models import Base, ConfigRow

WS_ORIGIN = "http://testserver"


def _unused_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class WSHarness:
    def __init__(self, tmp_path: Path, overrides: dict | None = None) -> None:
        self.idp = FakeOIDC()
        self.upstream = FakeMihomoWS()
        self.tmp_path = tmp_path
        base_overrides = {
            "server": {
                "public-url": "http://testserver/api",
                "allowed-origins": ["http://testserver"],
                "cookie-path": "/api",
            },
            "session": {"cookie-name": "zashd_session", "cookie-secure": False},
            "auth": {"oidc": {"redirect-url": "http://testserver/api/auth/callback"}},
            "proxy": {"ws-max-lifetime-seconds": 900, "ws-check-interval-seconds": 0.2},
        }
        if overrides:
            from conftest import deep_merge

            base_overrides = deep_merge(base_overrides, overrides)
        self.config: AppConfig = config_from_dict(base_config_dict(tmp_path, self.idp, base_overrides))
        db_path = self.config.database.url.replace("sqlite+aiosqlite:///", "")
        sync = sync_engine("sqlite:///" + db_path)
        Base.metadata.create_all(sync)
        with sync.begin() as conn:
            conn.execute(sqlite_insert(ConfigRow).values(id=1).on_conflict_do_nothing(index_elements=["id"]))
        sync.dispose()
        app = create_app(self.config)
        self._wrapped = PrefixStripMiddleware(app, "/api")
        self._tc = TestClient(self._wrapped, base_url="http://testserver", follow_redirects=False)

    def __enter__(self) -> "WSHarness":
        self.tc = self._tc.__enter__()
        return self

    def __exit__(self, *exc) -> None:
        try:
            self._tc.__exit__(*exc)
        finally:
            self.upstream.close()
            self.idp.close()

    def login(self, groups: list[str]) -> str:
        r = self.tc.get("/api/auth/login")
        assert r.status_code == 302, r.text
        cb = self.idp.authorize_callback(r.headers["location"], groups=groups)
        u = urlsplit(cb)
        r2 = self.tc.get(u.path + "?" + u.query)
        assert r2.status_code == 302, r2.text
        return r2.headers["location"]

    def csrf(self) -> str:
        r = self.tc.get("/api/auth/session")
        assert r.status_code == 200, r.text
        return r.json()["csrfToken"]

    def cookie(self) -> str:
        value = self.tc.cookies.get("zashd_session")
        assert value
        return f"zashd_session={value}"

    def seed(self, backends: list[dict], active_uuid: str) -> None:
        r = self.tc.put(
            "/api/config",
            json={"schemaVersion": 1, "settings": {}, "backends": backends, "activeUuid": active_uuid},
            headers={"Origin": WS_ORIGIN, "X-Zashd-CSRF": self.csrf()},
        )
        assert r.status_code == 200, r.text

    def ws_headers(self, origin: str | None = WS_ORIGIN) -> dict[str, str]:
        headers = {"Cookie": self.cookie()}
        if origin is not None:
            headers["Origin"] = origin
        return headers


@pytest.fixture
def ws_harness(tmp_path):
    with WSHarness(tmp_path) as h:
        yield h


def _expect_denial(h: WSHarness, path: str, headers: dict[str, str], status: int, code: str) -> None:
    with pytest.raises(WebSocketDenialResponse) as exc:
        with h.tc.websocket_connect(path, headers=headers):
            pass
    assert exc.value.status_code == status, exc.value.content
    payload = json.loads(exc.value.content)
    assert payload["error"]["code"] == code


def test_ws_writer_echo_and_token_isolation(ws_harness):
    h = ws_harness
    h.login(["/allowed"])
    backend = make_backend(h.upstream, uuid="b1", password="secret-token")
    h.seed([backend], "b1")
    cookie = h.cookie()
    with h.tc.websocket_connect(
        "/api/clash/logs?level=info&token=browser-junk",
        headers={"Origin": WS_ORIGIN, "Cookie": cookie},
    ) as sock:
        assert sock.receive_text() == "welcome"
        sock.send_text("hello")
        assert sock.receive_text() == "hello"
        sock.send_text("again")
        assert sock.receive_text() == "again"
    rec = h.upstream.last
    assert rec is not None
    # Browser ?token=... is stripped; other query parameters and raw path are kept.
    assert rec["path"] == "/logs?level=info"
    assert rec["headers"]["authorization"] == "Bearer secret-token"
    assert "cookie" not in rec["headers"]
    assert "origin" not in rec["headers"]


def test_ws_requires_session_and_origin(ws_harness):
    h = ws_harness
    # Unauthenticated (no cookie) → HTTP 401 denial before accept.
    _expect_denial(h, "/api/clash/traffic", {"Origin": WS_ORIGIN}, 401, "unauthenticated")
    h.login(["/allowed"])
    backend = make_backend(h.upstream, uuid="b1", password="secret-token")
    h.seed([backend], "b1")
    # Wrong / missing Origin → 403 denial.
    _expect_denial(h, "/api/clash/traffic", h.ws_headers("http://evil.example"), 403, "csrf_failed")
    _expect_denial(h, "/api/clash/traffic", h.ws_headers(None), 403, "csrf_failed")
    # Valid Origin reconnects.
    with h.tc.websocket_connect("/api/clash/traffic", headers=h.ws_headers()) as sock:
        assert sock.receive_text() == "welcome"


def test_ws_reader_allowed(ws_harness):
    h = ws_harness
    h.login(["/allowed"])
    backend = make_backend(h.upstream, uuid="b1", password="secret-token")
    h.seed([backend], "b1")
    r = h.tc.post("/api/auth/logout", headers={"Origin": WS_ORIGIN, "X-Zashd-CSRF": h.csrf()})
    assert r.status_code == 204
    h.login(["/readonly"])
    assert h.tc.get("/api/auth/session").json()["role"] == "reader"
    with h.tc.websocket_connect("/api/clash/traffic", headers=h.ws_headers()) as sock:
        assert sock.receive_text() == "welcome"
        sock.send_text("reader-msg")
        assert sock.receive_text() == "reader-msg"


def test_ws_token_missing_and_rejected_and_dae(ws_harness):
    h = ws_harness
    h.login(["/allowed"])
    cookie = h.cookie()
    # Missing token → 503 denial.
    backend = make_backend(h.upstream, uuid="b1", password="")
    h.seed([backend], "b1")
    _expect_denial(h, "/api/clash/traffic", {"Origin": WS_ORIGIN, "Cookie": cookie}, 503, "proxy_token_missing")
    # Wrong token (upstream rejects 401) → 503 denial.
    backend = make_backend(h.upstream, uuid="b2", password="wrong-token")
    h.seed([backend], "b2")
    _expect_denial(h, "/api/clash/traffic", {"Origin": WS_ORIGIN, "Cookie": cookie}, 503, "proxy_token_rejected")
    # Active dae backend is unsupported in URL mode.
    dae = make_backend(h.upstream, uuid="d1", type="dae", password="dae-token")
    h.seed([dae], "d1")
    _expect_denial(h, "/api/clash/traffic", {"Origin": WS_ORIGIN, "Cookie": cookie}, 503, "proxy_backend_unsupported")


def test_ws_upstream_close_propagated(ws_harness):
    h = ws_harness
    h.login(["/allowed"])
    backend = make_backend(h.upstream, uuid="b1", password="secret-token")
    h.seed([backend], "b1")
    with h.tc.websocket_connect("/api/clash/logs", headers=h.ws_headers()) as sock:
        assert sock.receive_text() == "welcome"
        sock.send_text("close-me")
        with pytest.raises(WebSocketDisconnect) as exc:
            for _ in range(5):
                sock.receive_text()
    assert exc.value.code == 1000


def test_ws_max_lifetime_closes_with_4401(tmp_path):
    with WSHarness(tmp_path, overrides={"proxy": {"ws-max-lifetime-seconds": 1, "ws-check-interval-seconds": 0.2}}) as h:
        h.login(["/allowed"])
        backend = make_backend(h.upstream, uuid="b1", password="secret-token")
        h.seed([backend], "b1")
        import time

        with h.tc.websocket_connect("/api/clash/traffic", headers=h.ws_headers()) as sock:
            assert sock.receive_text() == "welcome"
            time.sleep(1.4)
            with pytest.raises(WebSocketDisconnect) as exc:
                sock.receive_text()
        assert exc.value.code == 4401


def test_ws_session_expiry_closes_with_4401(tmp_path):
    with WSHarness(
        tmp_path,
        overrides={
            "session": {"cookie-name": "zashd_session", "cookie-secure": False, "idle-seconds": 1, "ttl-seconds": 60},
            "proxy": {"ws-max-lifetime-seconds": 60, "ws-check-interval-seconds": 0.2},
        },
    ) as h:
        h.login(["/allowed"])
        backend = make_backend(h.upstream, uuid="b1", password="secret-token")
        h.seed([backend], "b1")
        import time

        with h.tc.websocket_connect("/api/clash/traffic", headers=h.ws_headers()) as sock:
            assert sock.receive_text() == "welcome"
            time.sleep(1.5)
            with pytest.raises(WebSocketDisconnect) as exc:
                sock.receive_text()
        assert exc.value.code == 4401


def test_ws_large_upstream_message_rejected(tmp_path):
    with WSHarness(tmp_path, overrides={"proxy": {"ws-max-message-bytes": 4096, "ws-check-interval-seconds": 0.2}}) as h:
        h.login(["/allowed"])
        backend = make_backend(h.upstream, uuid="b1", password="secret-token")
        h.seed([backend], "b1")
        with h.tc.websocket_connect("/api/clash/traffic", headers=h.ws_headers()) as sock:
            assert sock.receive_text() == "welcome"
            sock.send_text("big")
            with pytest.raises(WebSocketDisconnect) as exc:
                sock.receive_text()
        # Oversized upstream frames are rejected (websockets may surface 1009 or
        # an abnormal 1011 depending on where the frame limit trips).
        assert exc.value.code in (1009, 1011)
