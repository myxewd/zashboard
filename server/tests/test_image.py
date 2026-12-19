"""Image proxy tests: auth, URL policy, SSRF, private allowlist, content checks, caching and limits."""

from __future__ import annotations

import ipaddress

import httpx
import pytest

from conftest import make_harness
from fake_image import FakeImageServer, PNG
from zashd.config import ConfigError


@pytest.fixture
def image_server():
    server = FakeImageServer()
    try:
        yield server
    finally:
        server.close()


async def _login(h, groups=None):
    r = await h.login(groups=groups or ["/allowed"])
    assert r.status_code == 302, r.text


def _local(image_server, path: str) -> str:
    return f"{image_server.base_url}{path}"


def _mock_image_transport(requests: list[httpx.Request]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, headers={"Content-Type": "image/png"}, content=PNG)

    return httpx.MockTransport(handler)


async def test_image_requires_session(harness):
    r = await harness.request("GET", "/image", params={"url": "https://example.com/a.png"})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "unauthenticated"
    assert r.headers["cache-control"] == "no-store"
    # Invalid URL is still 401 first (no information leak / auth order).
    r2 = await harness.request("GET", "/image")
    assert r2.status_code == 401


async def test_image_url_validation(harness):
    await _login(harness)
    cases = [
        (None, 400),
        ("", 400),
        ("data:image/png;base64,AAAA", 400),
        ("file:///etc/passwd", 400),
        ("ftp://example.com/a.png", 400),
        ("http://example.com/a.png", 400),  # http disabled by default
        ("https://user:pass@example.com/a.png", 400),
        ("https://example.com:8443/a.png", 400),
        ("https://", 400),
        ("https://example.com/a b.png", 400),
        ("https://example.com/a\nb.png", 400),
        ("https://" + "a" * 5000 + ".com/x", 400),
        ("https://testserver/api/x", 403),  # own origin blocked
    ]
    for url, expected in cases:
        params = {"url": url} if url is not None else None
        r = await harness.request("GET", "/image", params=params)
        assert r.status_code == expected, (url, r.status_code, r.text[:160])
        if expected == 403:
            assert r.json()["error"]["code"] == "image_blocked"
        if r.status_code >= 400:
            assert r.headers["cache-control"] == "no-store"


async def test_image_ssrf_blocks_private_loopback_metadata_and_mapped(tmp_path, fake_idp, image_server):
    async with make_harness(
        tmp_path,
        fake_idp,
        overrides={"devmode": True, "image-proxy": {"allow-http": True, "allow-nonstandard-ports": True}},
    ) as h:
        await _login(h)
        port = image_server.port
        blocked = [
            f"http://127.0.0.1:{port}/png",
            f"http://localhost:{port}/png",
            f"http://[::1]:{port}/png",
            f"http://[::ffff:127.0.0.1]:{port}/png",
            "http://169.254.169.254/latest/meta-data/",
            "http://100.64.0.1/x",
            "http://0.0.0.0/x",
            "http://[fd00:ec2::254]/x",
            "http://[fe80::1]/x",
        ]
        for url in blocked:
            r = await h.request("GET", "/image", params={"url": url})
            assert r.status_code == 403, (url, r.status_code, r.text[:160])
            assert r.json()["error"]["code"] == "image_blocked"
        assert image_server.hits == {}


async def test_image_private_cidr_allowlist_permits_matching_private_ip(tmp_path, fake_idp):
    requests: list[httpx.Request] = []

    async def resolver(host: str, port: int) -> list[str]:
        assert host == "static.coxre.net"
        return ["192.168.16.10"]

    async with make_harness(
        tmp_path,
        fake_idp,
        overrides={
            "devmode": True,
            "image-proxy": {
                "mode": "allowlist",
                "allowed-hosts": ["static.coxre.net"],
                "allowed-private-cidrs": ["192.168.16.10/32"],
            },
        },
        image_resolver=resolver,
        image_transport=_mock_image_transport(requests),
    ) as h:
        await _login(h)
        r = await h.request("GET", "/image", params={"url": "https://static.coxre.net/images/bg.png"})
        assert r.status_code == 200, r.text
        assert r.content == PNG
        assert r.headers["content-type"] == "image/png"
        assert len(requests) == 1
        req = requests[0]
        assert req.url.host == "192.168.16.10"
        assert req.url.path == "/images/bg.png"
        assert req.headers["host"] == "static.coxre.net"
        assert req.extensions.get("sni_hostname") == "static.coxre.net"


async def test_image_private_cidr_allowlist_keeps_unlisted_private_blocked(tmp_path, fake_idp):
    requests: list[httpx.Request] = []
    resolved = {
        "static.coxre.net": ["192.168.16.10"],
        "other.coxre.net": ["192.168.17.10"],
        "loopback.coxre.net": ["127.0.0.1"],
        "metadata.coxre.net": ["169.254.169.254"],
        "public.coxre.net": ["93.184.216.34"],
    }

    async def resolver(host: str, port: int) -> list[str]:
        return resolved[host]

    async with make_harness(
        tmp_path,
        fake_idp,
        overrides={
            "devmode": True,
            "image-proxy": {
                "mode": "allowlist",
                "allowed-hosts": ["*.coxre.net"],
                "allowed-private-cidrs": ["192.168.16.0/24"],
            },
        },
        image_resolver=resolver,
        image_transport=_mock_image_transport(requests),
    ) as h:
        await _login(h)
        for host in ("static.coxre.net", "public.coxre.net"):
            r = await h.request("GET", "/image", params={"url": f"https://{host}/a.png"})
            assert r.status_code == 200, (host, r.text)
        for url in (
            "https://other.coxre.net/a.png",
            "https://loopback.coxre.net/a.png",
            "https://metadata.coxre.net/a.png",
            "https://evil.example.com/a.png",
        ):
            r = await h.request("GET", "/image", params={"url": url})
            assert r.status_code == 403, (url, r.status_code, r.text[:160])
            assert r.json()["error"]["code"] == "image_blocked"
        assert len(requests) == 2


async def test_image_private_cidr_allowlist_handles_ipv4_mapped_ipv6(tmp_path, fake_idp):
    requests: list[httpx.Request] = []
    resolved = {
        "mapped.coxre.net": ["::ffff:192.168.16.10"],
        "mapped-unlisted.coxre.net": ["::ffff:192.168.16.11"],
        "mapped-net.coxre.net": ["::ffff:10.20.30.40"],
        "v6.coxre.net": ["fd00::1"],
    }

    async def resolver(host: str, port: int) -> list[str]:
        return resolved[host]

    async with make_harness(
        tmp_path,
        fake_idp,
        overrides={
            "devmode": True,
            "image-proxy": {
                "mode": "allowlist",
                "allowed-hosts": ["*.coxre.net"],
                "allowed-private-cidrs": ["192.168.16.10/32", "10.20.30.0/24", "fd00::/8"],
            },
        },
        image_resolver=resolver,
        image_transport=_mock_image_transport(requests),
    ) as h:
        await _login(h)
        for host in ("mapped.coxre.net", "mapped-net.coxre.net", "v6.coxre.net"):
            r = await h.request("GET", "/image", params={"url": f"https://{host}/a.png"})
            assert r.status_code == 200, (host, r.text)
        blocked = await h.request("GET", "/image", params={"url": "https://mapped-unlisted.coxre.net/a.png"})
        assert blocked.status_code == 403, blocked.text
        assert blocked.json()["error"]["code"] == "image_blocked"
        assert len(requests) == 3
        mapped_req = requests[0]
        assert ipaddress.ip_address(mapped_req.url.host).ipv4_mapped == ipaddress.ip_address("192.168.16.10")
        assert mapped_req.headers["host"] == "mapped.coxre.net"
        assert mapped_req.extensions.get("sni_hostname") == "mapped.coxre.net"


async def test_image_private_cidr_requires_allowlist_mode(tmp_path, fake_idp):
    with pytest.raises(ConfigError) as exc:
        async with make_harness(
            tmp_path,
            fake_idp,
            overrides={
                "devmode": True,
                "image-proxy": {"allowed-private-cidrs": ["192.168.16.10/32"]},
            },
        ):
            pass
    assert "allowed-private-cidrs" in str(exc.value)


async def test_image_dns_failure_fails_closed(tmp_path, fake_idp):
    async def failing_resolver(host: str, port: int) -> list[str]:
        raise OSError("dns failure")

    async with make_harness(tmp_path, fake_idp, image_resolver=failing_resolver) as h:
        await _login(h)
        r = await h.request("GET", "/image", params={"url": "https://images.example.test/a.png"})
        assert r.status_code == 502
        assert r.json()["error"]["code"] == "image_upstream_error"


async def test_image_success_headers_and_reader_allowed(tmp_path, fake_idp, image_server):
    async with make_harness(
        tmp_path,
        fake_idp,
        overrides={"devmode": True, "image-proxy": {"allow-http": True, "allow-nonstandard-ports": True}},
        image_allow_private=True,
    ) as h:
        await _login(h, ["/readonly"])
        url = _local(image_server, "/png")
        r = await h.request("GET", "/image", params={"url": url})
        assert r.status_code == 200, r.text
        assert r.content == PNG
        assert r.headers["content-type"] == "image/png"
        assert r.headers["content-length"] == str(len(PNG))
        assert r.headers["cache-control"].startswith("private, max-age=")
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["cross-origin-resource-policy"] == "same-origin"
        assert r.headers["content-disposition"] == "inline"
        headers = image_server.last_headers
        assert headers is not None
        assert headers["host"] == f"127.0.0.1:{image_server.port}"
        assert headers["user-agent"].startswith("zashd-image-proxy/")
        assert "cookie" not in headers
        assert "authorization" not in headers
        assert "referer" not in headers
        # Other image types.
        for path, ctype in (("/jpeg", "image/jpeg"), ("/gif", "image/gif"), ("/webp", "image/webp"), ("/avif", "image/avif")):
            rr = await h.request("GET", "/image", params={"url": _local(image_server, path)})
            assert rr.status_code == 200, (path, rr.text)
            assert rr.headers["content-type"] == ctype


async def test_image_content_validation(tmp_path, fake_idp, image_server):
    async with make_harness(
        tmp_path,
        fake_idp,
        overrides={"devmode": True, "image-proxy": {"allow-http": True, "allow-nonstandard-ports": True}},
        image_allow_private=True,
    ) as h:
        await _login(h)
        for path in ("/html", "/spoof", "/notype"):
            r = await h.request("GET", "/image", params={"url": _local(image_server, path)})
            assert r.status_code == 415, (path, r.status_code, r.text[:160])
            assert r.json()["error"]["code"] == "image_unsupported_type"
        # SVG rejected by default.
        r = await h.request("GET", "/image", params={"url": _local(image_server, "/svg")})
        assert r.status_code == 415


async def test_image_svg_allowed_with_sandbox_headers(tmp_path, fake_idp, image_server):
    async with make_harness(
        tmp_path,
        fake_idp,
        overrides={
            "devmode": True,
            "image-proxy": {"allow-http": True, "allow-nonstandard-ports": True, "allow-svg": True},
        },
        image_allow_private=True,
    ) as h:
        await _login(h)
        r = await h.request("GET", "/image", params={"url": _local(image_server, "/svg")})
        assert r.status_code == 200, r.text
        assert r.headers["content-type"] == "image/svg+xml"
        csp = r.headers["content-security-policy"]
        assert "sandbox" in csp and "default-src 'none'" in csp
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["content-disposition"] == "inline"


async def test_image_redirects_rejected(tmp_path, fake_idp, image_server):
    async with make_harness(
        tmp_path,
        fake_idp,
        overrides={"devmode": True, "image-proxy": {"allow-http": True, "allow-nonstandard-ports": True}},
        image_allow_private=True,
    ) as h:
        await _login(h)
        r = await h.request("GET", "/image", params={"url": _local(image_server, "/redirect")})
        assert r.status_code == 502
        assert r.json()["error"]["code"] == "image_upstream_error"
        assert image_server.hits.get("/redirect") == 1
        assert not image_server.hits.get("/png")


async def test_image_size_and_chunked_limits(tmp_path, fake_idp, image_server):
    async with make_harness(
        tmp_path,
        fake_idp,
        overrides={
            "devmode": True,
            "image-proxy": {"allow-http": True, "allow-nonstandard-ports": True, "max-bytes": 1024},
        },
        image_allow_private=True,
    ) as h:
        await _login(h)
        for path in ("/large", "/large-chunked"):
            r = await h.request("GET", "/image", params={"url": _local(image_server, path)})
            assert r.status_code == 413, (path, r.status_code, r.text[:160])
            assert r.json()["error"]["code"] == "image_too_large"


async def test_image_timeout(tmp_path, fake_idp, image_server):
    async with make_harness(
        tmp_path,
        fake_idp,
        overrides={
            "devmode": True,
            "image-proxy": {"allow-http": True, "allow-nonstandard-ports": True, "timeout-seconds": 0.2},
        },
        image_allow_private=True,
    ) as h:
        await _login(h)
        r = await h.request("GET", "/image", params={"url": _local(image_server, "/slow")})
        assert r.status_code == 504, (r.status_code, r.text[:160])
        assert r.json()["error"]["code"] == "image_upstream_timeout"


async def test_image_cache_hit_and_headers(tmp_path, fake_idp, image_server):
    cache_dir = tmp_path / "image-cache"
    async with make_harness(
        tmp_path,
        fake_idp,
        overrides={
            "devmode": True,
            "image-proxy": {
                "allow-http": True,
                "allow-nonstandard-ports": True,
                "cache-dir": str(cache_dir),
                "cache-ttl-seconds": 3600,
            },
        },
        image_allow_private=True,
    ) as h:
        await _login(h)
        url = _local(image_server, "/png")
        r1 = await h.request("GET", "/image", params={"url": url})
        assert r1.status_code == 200
        assert r1.headers["cache-control"] == "private, max-age=3600"
        assert image_server.hits.get("/png") == 1
        r2 = await h.request("GET", "/image", params={"url": url})
        assert r2.status_code == 200
        assert r2.content == PNG
        assert image_server.hits.get("/png") == 1
        assert any(p.suffix == ".bin" for p in cache_dir.iterdir())
        # Errors are not cached: a 302 redirect is re-fetched each time and not cached.
        r3 = await h.request("GET", "/image", params={"url": _local(image_server, "/redirect")})
        assert r3.status_code == 502
        r4 = await h.request("GET", "/image", params={"url": _local(image_server, "/redirect")})
        assert r4.status_code == 502
        assert image_server.hits.get("/redirect") == 2


async def test_image_allowlist_mode(tmp_path, fake_idp, image_server):
    async with make_harness(
        tmp_path,
        fake_idp,
        overrides={
            "devmode": True,
            "image-proxy": {
                "mode": "allowlist",
                "allowed-hosts": ["127.0.0.1"],
                "allow-http": True,
                "allow-nonstandard-ports": True,
            },
        },
        image_allow_private=True,
    ) as h:
        await _login(h)
        ok = await h.request("GET", "/image", params={"url": _local(image_server, "/png")})
        assert ok.status_code == 200
        blocked = await h.request("GET", "/image", params={"url": f"http://localhost:{image_server.port}/png"})
        assert blocked.status_code == 403
        assert blocked.json()["error"]["code"] == "image_blocked"


async def test_image_rate_limit_and_methods(tmp_path, fake_idp, image_server):
    async with make_harness(
        tmp_path,
        fake_idp,
        overrides={
            "devmode": True,
            "image-proxy": {
                "allow-http": True,
                "allow-nonstandard-ports": True,
                "rate-limit-per-minute": 1,
            },
        },
        image_allow_private=True,
    ) as h:
        await _login(h)
        url = _local(image_server, "/png")
        first = await h.request("GET", "/image", params={"url": url})
        assert first.status_code == 200
        second = await h.request("GET", "/image", params={"url": url})
        assert second.status_code == 429
        assert second.json()["error"]["code"] == "rate_limited"
        assert second.headers["retry-after"] == "60"
        head = await h.client.head("/api/image", params={"url": url})
        assert head.status_code == 405
        post = await h.request("POST", "/image", params={"url": url}, csrf=True)
        assert post.status_code == 405


async def test_image_disabled(tmp_path, fake_idp):
    async with make_harness(
        tmp_path,
        fake_idp,
        overrides={"devmode": True, "image-proxy": {"enabled": False}},
    ) as h:
        await _login(h)
        r = await h.request("GET", "/image", params={"url": "https://example.com/a.png"})
        assert r.status_code == 404
        assert r.json()["error"]["code"] == "image_proxy_disabled"
