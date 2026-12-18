"""Mihomo HTTP proxy tests: token semantics, raw paths, roles, CSRF, streaming."""

from __future__ import annotations

import socket
from urllib.parse import quote, urlsplit

import pytest

from conftest import make_backend, make_harness
from fake_mihomo import FakeMihomo


def _unused_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture
def mihomo():
    server = FakeMihomo()
    try:
        yield server
    finally:
        server.close()


async def _writer(h):
    r = await h.login(groups=["/allowed"])
    assert r.status_code == 302, r.text


async def _reader(h):
    r = await h.login(groups=["/readonly"])
    assert r.status_code == 302, r.text


async def _seed_backend(h, mihomo, **overrides):
    backend = make_backend(mihomo, **overrides)
    await h.seed_config(backends=[backend], active_uuid=backend["uuid"])
    return backend


async def test_writer_proxy_get_injects_token_and_strips_browser_auth_and_cookie(harness, mihomo):
    await _writer(harness)
    await _seed_backend(harness, mihomo)
    session_cookie = harness.client.cookies.get("__Secure-zashd_session")
    assert session_cookie
    r = await harness.request(
        "GET",
        "/clash/version",
        headers={
            "Authorization": "Bearer browser-junk",
            "Cookie": f"__Secure-zashd_session={session_cookie}; evil=1",
            "X-Custom": "nope",
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["version"] == "v1.19.0-fake"
    rec = mihomo.last
    assert rec is not None
    assert rec["method"] == "GET"
    assert rec["target"] == "/version"
    assert rec["headers"]["authorization"] == "Bearer secret-token"
    assert "cookie" not in rec["headers"]
    assert "origin" not in rec["headers"]
    assert "x-custom" not in rec["headers"]
    assert "x-zashd-csrf" not in rec["headers"]
    assert mihomo.requests == [rec]
    assert r.headers["cache-control"] == "no-store"


async def test_proxy_methods_and_body_forwarding(harness, mihomo):
    await _writer(harness)
    await _seed_backend(harness, mihomo)
    cases = [
        ("POST", "/configs", {"path": "", "payload": "x"}),
        ("PUT", "/proxies/group-a", {"name": "node-1"}),
        ("PATCH", "/configs", {"mode": "rule"}),
        ("DELETE", "/connections/abc", None),
    ]
    for method, path, payload in cases:
        kwargs = {"json": payload} if payload is not None else {}
        r = await harness.request(method, "/clash" + path, **kwargs)
        assert r.status_code == 200, (method, r.text)
        rec = mihomo.last
        assert rec is not None
        assert rec["method"] == method
        assert rec["target"] == path
        if payload is not None:
            assert rec["body"] == __import__("json").dumps(payload, separators=(",", ":"))
            assert rec["headers"]["content-type"].startswith("application/json")
        assert rec["headers"]["authorization"] == "Bearer secret-token"


async def test_raw_path_and_query_preserved(harness, mihomo):
    await _writer(harness)
    await _seed_backend(harness, mihomo)
    raw = "/proxies/a%2Fb/US..01/x%7Cy/x%20y/%F0%9F%98%80?url=https%3A%2F%2Fexample.com%2F&timeout=5000"
    r = await harness.request("GET", "/clash" + raw)
    assert r.status_code == 200, r.text
    rec = mihomo.last
    assert rec is not None
    assert rec["target"] == raw
    # The echo body proves the request target seen by the upstream.
    body = r.json()
    assert body["target"] == raw
    assert body["method"] == "GET"


async def test_root_and_streaming(harness, mihomo):
    await _writer(harness)
    await _seed_backend(harness, mihomo)
    r = await harness.request("GET", "/clash")
    assert r.status_code == 200, r.text
    assert mihomo.last["target"] == "/"
    mihomo.stream_chunks = [b'{"up":1,"down":2}\n', b'{"up":3,"down":4}\n']
    r = await harness.request("GET", "/clash/traffic")
    assert r.status_code == 200
    assert r.content == b'{"up":1,"down":2}\n{"up":3,"down":4}\n'
    assert r.headers["content-type"].startswith("application/json")
    assert mihomo.last["target"] == "/traffic"


async def test_response_header_filtering(harness, mihomo):
    await _writer(harness)
    await _seed_backend(harness, mihomo)
    mihomo.extra_headers = {
        "Set-Cookie": "upstream=1; Path=/",
        "WWW-Authenticate": "Basic realm=upstream",
        "Access-Control-Allow-Origin": "*",
        "X-Upstream": "kept",
    }
    r = await harness.request("GET", "/clash/version", origin=None)
    assert r.status_code == 200
    assert "set-cookie" not in {k.lower() for k in r.headers.keys()}
    assert "www-authenticate" not in {k.lower() for k in r.headers.keys()}
    # Upstream CORS '*' must not be forwarded; without an Origin zashd adds none.
    assert "access-control-allow-origin" not in {k.lower() for k in r.headers.keys()}
    assert r.headers.get("x-upstream") == "kept"
    assert r.headers["cache-control"] == "no-store"
    # With an allowed Origin, zashd adds its own exact-origin CORS headers.
    r2 = await harness.request("GET", "/clash/version", headers={"X-Check": "1"})
    assert r2.status_code == 200
    assert r2.headers["access-control-allow-origin"] == "https://testserver"


async def test_upstream_redirect_not_followed(harness, mihomo):
    await _writer(harness)
    await _seed_backend(harness, mihomo)
    mihomo.redirect_to = mihomo.base_url + "/target"
    r = await harness.request("GET", "/clash/redirect-me")
    assert r.status_code == 302
    assert len(mihomo.requests) == 1
    assert mihomo.last["target"] == "/redirect-me"
    assert not any(req["target"] == "/target" for req in mihomo.requests)


async def test_missing_token_returns_503_proxy_token_missing(harness, mihomo):
    await _writer(harness)
    await _seed_backend(harness, mihomo, password="")
    r = await harness.request("GET", "/clash/version")
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "proxy_token_missing"
    assert mihomo.requests == []
    assert r.headers["cache-control"] == "no-store"


async def test_wrong_token_returns_503_proxy_token_rejected(harness, mihomo):
    await _writer(harness)
    await _seed_backend(harness, mihomo, password="wrong-token")
    r = await harness.request("GET", "/clash/version")
    assert r.status_code == 503
    body = r.json()
    assert body["error"]["code"] == "proxy_token_rejected"
    assert "Unauthorized" not in body["error"]["message"]
    assert mihomo.last["headers"]["authorization"] == "Bearer wrong-token"
    # 403 from mihomo maps to the same 503.
    mihomo.auth_mode = "always_403"
    r2 = await harness.request("GET", "/clash/version")
    assert r2.status_code == 503
    assert r2.json()["error"]["code"] == "proxy_token_rejected"


async def test_not_configured_dae_and_unreachable_and_timeout(tmp_path, fake_idp, mihomo):
    async with make_harness(tmp_path, fake_idp, overrides={"devmode": True}) as h:
        await _writer(h)
        r = await h.request("GET", "/clash/version")
        assert r.status_code == 503
        assert r.json()["error"]["code"] == "proxy_not_configured"
        dae = make_backend(mihomo, uuid="dae-1", type="dae", password="dae-token")
        await h.seed_config(backends=[dae], active_uuid="dae-1")
        r = await h.request("GET", "/clash/version")
        assert r.status_code == 503
        assert r.json()["error"]["code"] == "proxy_backend_unsupported"
        # Unreachable upstream: unresolvable host maps to ConnectError -> 502.
        backend = make_backend(mihomo, uuid="dead", host="nonexistent.invalid", port="9090", password="secret-token")
        await h.seed_config(backends=[backend], active_uuid="dead")
        r = await h.request("GET", "/clash/version")
        assert r.status_code == 502, r.text
        assert r.json()["error"]["code"] == "proxy_upstream_unreachable"
    # Timeout uses a short read timeout.
    async with make_harness(
        tmp_path / "timeout",
        fake_idp,
        overrides={"devmode": True, "proxy": {"connect-timeout-seconds": 0.2, "read-timeout-seconds": 0.2}},
    ) as h:
        await _writer(h)
        mihomo.delay = 0.8
        await _seed_backend(h, mihomo)
        r = await h.request("GET", "/clash/version")
        assert r.status_code == 504
        assert r.json()["error"]["code"] == "proxy_upstream_timeout"
        mihomo.delay = 0.0


async def test_reader_get_and_ws_allowed_but_writes_forbidden(harness, mihomo):
    await _writer(harness)
    await _seed_backend(harness, mihomo)
    await harness.request("POST", "/auth/logout")
    await _reader(harness)
    r = await harness.request("GET", "/clash/version")
    assert r.status_code == 200
    for method, path in (("POST", "/configs"), ("PUT", "/proxies/g"), ("PATCH", "/configs"), ("DELETE", "/connections/x")):
        r = await harness.request(method, "/clash" + path, json={} if method in ("POST", "PUT", "PATCH") else None)
        assert r.status_code == 403, (method, r.text)
        assert r.json()["error"]["code"] == "read_only"
    # CSRF check precedes the reader check.
    r = await harness.request("POST", "/clash/configs", json={}, csrf=False)
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "csrf_failed"
    # No upstream mutation reached mihomo.
    assert all(req["method"] == "GET" for req in mihomo.requests)


async def test_writer_devmode_false_can_mutate_mihomo(tmp_path, fake_idp, mihomo):
    async with make_harness(tmp_path, fake_idp, overrides={"devmode": False}) as h:
        await _writer(h)
        await _seed_backend(h, mihomo)
        r = await h.request("POST", "/clash/configs", json={"mode": "rule"})
        assert r.status_code == 200, r.text
        assert mihomo.last["method"] == "POST"
        r = await h.request("GET", "/clash/version")
        assert r.status_code == 200


async def test_csrf_and_origin_and_fetch_metadata(harness, mihomo):
    await _writer(harness)
    await _seed_backend(harness, mihomo)
    # GET needs no CSRF.
    assert (await harness.request("GET", "/clash/version", csrf=False)).status_code == 200
    # Unsafe methods require CSRF.
    for csrf in (False, "wrong"):
        r = await harness.request("POST", "/clash/configs", json={}, csrf=csrf)
        assert r.status_code == 403
        assert r.json()["error"]["code"] == "csrf_failed"
    # Fetch Metadata cross-site is rejected on all /clash HTTP methods.
    r = await harness.request("GET", "/clash/version", headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "csrf_failed"
    r = await harness.request("POST", "/clash/configs", json={}, headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    # Disallowed / null Origin rejected.
    for origin in ("https://evil.example", "null"):
        r = await harness.request("GET", "/clash/version", origin=origin)
        assert r.status_code == 403
    # Allowed cross-origin GET gets CORS headers; cross-site fetch metadata still blocks clash.
    r = await harness.request("GET", "/clash/version", headers={"Sec-Fetch-Site": "same-site"})
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == "https://testserver"
    assert r.headers["access-control-allow-credentials"] == "true"
    # OPTIONS preflight is handled before auth, without credentials.
    pre = await harness.client.options(
        "/api/clash/version",
        headers={
            "Origin": "https://testserver",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type, x-zashd-csrf",
        },
    )
    assert pre.status_code == 204
    assert pre.headers["access-control-allow-origin"] == "https://testserver"
    assert pre.headers["access-control-allow-credentials"] == "true"
    assert "x-zashd-csrf" in pre.headers["access-control-allow-headers"].lower()
    assert "set-cookie" not in pre.headers
    bad = await harness.client.options(
        "/api/clash/version",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
    )
    assert bad.status_code == 403
    assert "access-control-allow-origin" not in bad.headers
    nul = await harness.client.options(
        "/api/clash/version",
        headers={"Origin": "null", "Access-Control-Request-Method": "GET"},
    )
    assert nul.status_code == 403
    badh = await harness.client.options(
        "/api/clash/version",
        headers={"Origin": "https://testserver", "Access-Control-Request-Method": "GET", "Access-Control-Request-Headers": "authorization"},
    )
    assert badh.status_code == 403


async def test_traversal_and_control_paths_rejected(harness, mihomo):
    await _writer(harness)
    await _seed_backend(harness, mihomo)
    bad_paths = [
        "/clash/proxies/%2e%2e/secret",
        "/clash/proxies/%2E%2E/secret",
        "/clash/proxies/%2e/x",
        "/clash//evil.example/x",
        "/clash/proxies/a%5cb",
        "/clash/proxies/a%00b",
    ]
    for path in bad_paths:
        r = await harness.client.get("/api" + path)
        assert r.status_code == 400, (path, r.status_code, r.text[:120])
        assert r.json()["error"]["code"] in ("invalid_path", "invalid_query")
    assert mihomo.requests == []
    # Names containing '..' inside a segment and %2F are allowed.
    r = await harness.request("GET", "/clash/proxies/US..01/a%2Fb")
    assert r.status_code == 200, r.text
    assert mihomo.last["target"] == "/proxies/US..01/a%2Fb"


async def test_disallowed_methods_and_body_limit(tmp_path, fake_idp, mihomo):
    async with make_harness(
        tmp_path,
        fake_idp,
        overrides={"devmode": True, "proxy": {"max-body-bytes": 128, "connect-timeout-seconds": 1.0, "read-timeout-seconds": 2.0}},
    ) as h:
        await _writer(h)
        await _seed_backend(h, mihomo)
        for method in ("HEAD", "TRACE"):
            r = await h.client.request(method, "/api/clash/version", headers={"Origin": "https://testserver"})
            assert r.status_code == 405, (method, r.status_code)
            if method != "HEAD":
                assert r.json()["error"]["code"] == "method_not_allowed"
        big = b"x" * 256
        r = await h.request("POST", "/clash/configs", content=big, headers={"Content-Type": "text/plain"})
        assert r.status_code == 413
        assert r.json()["error"]["code"] == "payload_too_large"
        assert mihomo.requests == []
        # A body under the cap is streamed/forwarded.
        r = await h.request("POST", "/clash/configs", content=b"x" * 64, headers={"Content-Type": "text/plain"})
        assert r.status_code == 200
        assert mihomo.last["body"] == "x" * 64
