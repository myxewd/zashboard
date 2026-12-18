"""OIDC login/callback, role, CSRF, logout and redirect-safety tests (fake Keycloak)."""

from __future__ import annotations

import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy import select

from conftest import make_harness
from fake_oidc import FakeOIDC
from zashd.models import SessionRow


def _auth_query(url: str) -> dict[str, str]:
    return {k: v[-1] for k, v in parse_qs(urlsplit(url).query, keep_blank_values=True).items()}


async def _begin_login(h, **params) -> httpx.Response:
    return await h.client.get("/api/auth/login", params=params)


async def _do_login(h, groups=None, **kwargs):
    r = await _begin_login(h)
    assert r.status_code == 302, r.text
    cb = h.idp.authorize_callback(r.headers["location"], groups=groups, **kwargs)
    u = urlsplit(cb)
    return await h.client.get(u.path + ("?" + u.query if u.query else ""))


async def _session_row(h, cookie_value: str):
    from zashd.auth.sessions import hash_token

    async with h.app.state.session_factory() as s:
        return await s.get(SessionRow, hash_token(cookie_value))


async def test_writer_login_flow_cookie_and_session(harness):
    return_to = "https://testserver/#/proxies"
    r = await _begin_login(harness, return_to=return_to)
    assert r.status_code == 302
    auth_url = r.headers["location"]
    q = _auth_query(auth_url)
    assert auth_url.startswith(harness.idp.issuer + "/protocol/openid-connect/auth?")
    assert q["client_id"] == "zashboard"
    assert q["response_type"] == "code"
    assert q["redirect_uri"] == "https://testserver/api/auth/callback"
    assert q["response_mode"] == "query"
    assert q["code_challenge_method"] == "S256"
    assert len(q["code_challenge"]) >= 43
    assert q["state"] and q["nonce"]
    assert "prompt" not in q
    set_cookies = r.headers.get_list("set-cookie")
    def _lc(c: str) -> str:
        return c.lower()
    assert any("__secure-zashd_oidc=" in _lc(c) and "httponly" in _lc(c) and "secure" in _lc(c) and "path=/api" in _lc(c) for c in set_cookies)
    cb = harness.idp.authorize_callback(auth_url, groups=["/allowed"])
    u = urlsplit(cb)
    r2 = await harness.client.get(u.path + "?" + u.query)
    assert r2.status_code == 302, r2.text
    assert r2.headers["location"] == return_to
    cookies = r2.headers.get_list("set-cookie")
    session_cookie = next(c for c in cookies if c.startswith("__Secure-zashd_session="))
    sc = session_cookie.lower()
    assert "httponly" in sc
    assert "secure" in sc
    assert "samesite=lax" in sc
    assert "path=/api" in sc
    assert "max-age=3600" in sc
    assert "domain=" not in sc
    # OIDC transaction cookie is cleared after the callback.
    assert any(c.startswith("__Secure-zashd_oidc=null") or "max-age=0" in c.lower() for c in cookies)
    s = await harness.client.get("/api/auth/session")
    assert s.status_code == 200
    body = s.json()
    assert body["user"] == {
        "sub": "user-1",
        "name": "Test User",
        "username": "testuser",
        "email": "test@example.com",
        "groups": ["/allowed"],
    }
    assert body["role"] == "writer"
    assert body["devmode"] is True
    assert body["capabilities"] == {"writeConfig": True, "writeMihomo": True}
    assert body["csrfToken"]
    assert s.headers["cache-control"] == "no-store"
    # Session token is opaque and stored only as a hash.
    raw = harness.client.cookies.get("__Secure-zashd_session")
    assert raw and len(raw) >= 40
    row = await _session_row(harness, raw)
    assert row is not None
    assert row.subject == "user-1"
    assert row.groups == ["/allowed"]
    assert row.token_hash != raw.encode()
    assert row.csrf_hash != body["csrfToken"].encode()


async def test_reader_login_role_and_capabilities(harness):
    r = await _do_login(harness, groups=["/readonly"])
    assert r.status_code == 302
    s = await harness.client.get("/api/auth/session")
    assert s.status_code == 200
    assert s.json()["role"] == "reader"
    assert s.json()["capabilities"] == {"writeConfig": False, "writeMihomo": False}
    # Reader can read config.
    assert (await harness.client.get("/api/config")).status_code == 200


async def test_prompt_login_is_forwarded_and_other_prompt_rejected(harness):
    r = await _begin_login(harness, prompt="login")
    assert r.status_code == 302
    assert _auth_query(r.headers["location"]).get("prompt") == "login"
    r2 = await _begin_login(harness, prompt="consent")
    assert r2.status_code == 400
    assert r2.headers["content-type"].startswith("text/html")
    assert "prompt=login" not in r2.headers.get("location", "")


@pytest.mark.parametrize(
    "groups",
    [[], ["/other"], ["/allowed/sub"], ["/Allowed"], ["/evr/zashd-lab/sub"]],
)
async def test_forbidden_groups_get_403_page(harness, groups):
    r = await _do_login(harness, groups=groups)
    assert r.status_code == 403
    assert r.headers["content-type"].startswith("text/html")
    assert r.headers["cache-control"] == "no-store"
    text = r.text
    assert "Access denied" in text
    # Group configuration values must not leak into the page.
    assert "/allowed" not in text
    assert "/readonly" not in text
    s = await harness.client.get("/api/auth/session")
    assert s.status_code == 401


async def test_group_claim_shapes_missing_empty_non_list(harness):
    for kwargs in (
        {"groups": None, "remove_claims": ["groups"]},
        {"groups": []},
        {"claims_override": {"groups": "/allowed"}},
        {"claims_override": {"groups": ["/allowed", 3]}},
        {"claims_override": {"groups": {"a": "/allowed"}}},
    ):
        r = await _do_login(harness, **kwargs)
        assert r.status_code == 403, (kwargs, r.status_code, r.text[:200])
        assert "Access denied" in r.text


async def test_exact_direct_membership_and_trimming(harness):
    # Exact group path matches after trimming whitespace in claim entries.
    r = await _do_login(harness, groups=[" /allowed "])
    assert r.status_code == 302, r.text
    s = await harness.client.get("/api/auth/session")
    assert s.json()["role"] == "writer"
    assert s.json()["user"]["groups"] == ["/allowed"]


async def test_role_conflict_rejects_login_and_revokes_existing_sessions(harness):
    r = await _do_login(harness, groups=["/allowed"])
    assert r.status_code == 302
    old_cookie = harness.client.cookies.get("__Secure-zashd_session")
    assert old_cookie
    assert (await harness.client.get("/api/auth/session")).status_code == 200

    r2 = await _do_login(harness, groups=["/allowed", "/readonly"])
    assert r2.status_code == 403
    assert r2.headers["content-type"].startswith("text/html")
    assert "both" in r2.text.lower()
    assert "/allowed" not in r2.text and "/readonly" not in r2.text
    # No new session; old session has been revoked and its cookie cleared.
    row = await _session_row(harness, old_cookie)
    assert row is not None and row.revoked_at is not None
    s = await harness.client.get("/api/auth/session")
    assert s.status_code == 401


async def test_role_recompute_writer_to_reader_and_conflict_and_forbidden(harness, tmp_path, fake_idp):
    # Writer -> reader when the group lists are reloaded.
    r = await _do_login(harness, groups=["/allowed"])
    assert r.status_code == 302
    oidc = harness.app.state.config.auth.oidc
    oidc.allowed_grp = []
    oidc.readonly_grp = ["/allowed"]
    s = await harness.client.get("/api/auth/session")
    assert s.status_code == 200
    assert s.json()["role"] == "reader"
    assert s.json()["capabilities"] == {"writeConfig": False, "writeMihomo": False}
    # Reader is now rejected for config writes.
    r = await harness.request("PUT", "/config", json={"schemaVersion": 1, "settings": {}}, headers={"If-Match": '"0"'})
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "read_only"

    # Conflict introduced by reload: the session's stored groups match both lists.
    async with make_harness(tmp_path / "conflict", fake_idp, overrides={"devmode": True}) as h2:
        r = await _do_login(h2, groups=["/allowed", "/extra"])
        assert r.status_code == 302
        oidc2 = h2.app.state.config.auth.oidc
        oidc2.allowed_grp = ["/allowed"]
        oidc2.readonly_grp = ["/extra"]
        s = await h2.client.get("/api/auth/session")
        assert s.status_code == 403
        assert s.json()["error"]["code"] == "role_conflict"
        cookie = h2.client.cookies.get("__Secure-zashd_session")
        # Cookie is cleared; the DB row is revoked.
        assert cookie is None
        s2 = await h2.client.get("/api/auth/session")
        assert s2.status_code == 401

    # Forbidden introduced by reload: no group matches any more; session revoked.
    async with make_harness(tmp_path / "forbidden", fake_idp, overrides={"devmode": True}) as h3:
        r = await _do_login(h3, groups=["/allowed"])
        assert r.status_code == 302
        old = h3.client.cookies.get("__Secure-zashd_session")
        oidc3 = h3.app.state.config.auth.oidc
        oidc3.allowed_grp = ["/different"]
        oidc3.readonly_grp = []
        s = await h3.client.get("/api/config")
        assert s.status_code == 403
        assert s.json()["error"]["code"] == "forbidden"
        row = await _session_row(h3, old)
        assert row is not None and row.revoked_at is not None


async def test_writer_devmode_false_keeps_mihomo_capability(tmp_path, fake_idp):
    async with make_harness(tmp_path, fake_idp, overrides={"devmode": False}) as h:
        r = await _do_login(h, groups=["/allowed"])
        assert r.status_code == 302
        s = await h.client.get("/api/auth/session")
        assert s.json()["capabilities"] == {"writeConfig": False, "writeMihomo": True}
        # Reader still cannot write mihomo.
        await h.request("POST", "/auth/logout")
        r = await _do_login(h, groups=["/readonly"])
        assert r.status_code == 302
        s = await h.client.get("/api/auth/session")
        assert s.json()["capabilities"] == {"writeConfig": False, "writeMihomo": False}


async def test_state_mismatch_missing_and_replay(harness):
    r = await _begin_login(harness)
    auth_url = r.headers["location"]
    cb = harness.idp.authorize_callback(auth_url, groups=["/allowed"])
    u = urlsplit(cb)
    # Wrong state → 400 page; no session.
    q = parse_qs(u.query)
    bad = {"code": q["code"][0], "state": "wrong-state"}
    r2 = await harness.client.get("/api/auth/callback", params=bad)
    assert r2.status_code == 400
    assert r2.headers["content-type"].startswith("text/html")
    assert (await harness.client.get("/api/auth/session")).status_code == 401
    # Fresh flow: callback succeeds once; replay fails.
    r = await _begin_login(harness)
    cb = harness.idp.authorize_callback(r.headers["location"], groups=["/allowed"])
    u = urlsplit(cb)
    r2 = await harness.client.get(u.path + "?" + u.query)
    assert r2.status_code == 302
    r3 = await harness.client.get(u.path + "?" + u.query)
    assert r3.status_code == 400
    # Missing state entirely → 400.
    r4 = await harness.client.get("/api/auth/callback", params={"code": "abc"})
    assert r4.status_code == 400


async def test_callback_error_query(harness):
    r = await harness.client.get("/api/auth/callback", params={"error": "access_denied", "state": "x"})
    assert r.status_code == 400
    assert "Sign-in could not be completed" in r.text
    assert (await harness.client.get("/api/auth/session")).status_code == 401


@pytest.mark.parametrize(
    "token_kwargs",
    [
        {"sign_with_wrong_key": True},
        {"alg": "none"},
        {"claims_override": {"nonce": "bad-nonce"}},
        {"claims_override": {"aud": "other-client"}},
        {"claims_override": {"iss": "http://evil.example/realms/test"}},
        {"claims_override": {"exp": int(time.time()) - 120}},
        {"remove_claims": ["sub"]},
    ],
)
async def test_invalid_id_tokens_rejected(harness, token_kwargs):
    r = await _do_login(harness, groups=["/allowed"], **token_kwargs)
    assert r.status_code == 400, (token_kwargs, r.status_code, r.text[:200])
    assert r.headers["content-type"].startswith("text/html")
    assert (await harness.client.get("/api/auth/session")).status_code == 401


async def test_pkce_failure_rejected(harness):
    harness.idp.fail_pkce = True
    r = await _do_login(harness, groups=["/allowed"])
    assert r.status_code == 400
    assert (await harness.client.get("/api/auth/session")).status_code == 401


async def test_token_endpoint_error_maps_to_error_page(harness):
    harness.idp.token_error = (500, {"error": "server_error"})
    r = await _do_login(harness, groups=["/allowed"])
    assert r.status_code == 502
    assert r.headers["content-type"].startswith("text/html")
    assert (await harness.client.get("/api/auth/session")).status_code == 401


async def test_discovery_issuer_mismatch_fails_closed(tmp_path, fake_idp):
    async with make_harness(
        tmp_path,
        fake_idp,
        overrides={
            "auth": {
                "oidc": {
                    "issuer": fake_idp.issuer + "/other",
                    "discovery-url": fake_idp.issuer + "/.well-known/openid-configuration",
                }
            }
        },
    ) as h:
        r = await _begin_login(h)
        assert r.status_code == 502
        assert r.headers["content-type"].startswith("text/html")


async def test_explicit_endpoint_overrides(tmp_path):
    # Discovery advertises broken endpoints; explicit config overrides fix them.
    idp = FakeOIDC(
        discovery_advertise={
            "authorization_endpoint": "http://127.0.0.1:1/bad-auth",
            "token_endpoint": "http://127.0.0.1:1/bad-token",
            "jwks_uri": "http://127.0.0.1:1/bad-jwks",
        }
    )
    try:
        real = idp.issuer + "/protocol/openid-connect"
        async with make_harness(
            tmp_path,
            idp,
            overrides={
                "auth": {
                    "oidc": {
                        "authorization-endpoint": real + "/auth",
                        "token-endpoint": real + "/token",
                        "jwks-uri": real + "/certs",
                    }
                }
            },
        ) as h:
            r = await _do_login(h, groups=["/allowed"])
            assert r.status_code == 302, r.text
            assert (await h.client.get("/api/auth/session")).status_code == 200
    finally:
        idp.close()


async def test_return_to_validation_and_redirects(harness):
    bad_targets = [
        "https://evil.example/x",
        "//evil.example/x",
        "/\\evil.example/x",
        "javascript:alert(1)",
        "https://testserver.evil.example/x",
        "https://user:pass@testserver/x",
        "https://testserver@evil.example/x",
    ]
    for target in bad_targets:
        r = await _begin_login(harness, return_to=target)
        assert r.status_code == 400, (target, r.status_code, r.text[:100])
        assert r.headers["content-type"].startswith("text/html")
    for target in ("/ui/#/proxies", "https://testserver/#/setup"):
        r = await _begin_login(harness, return_to=target)
        assert r.status_code == 302
        cb = harness.idp.authorize_callback(r.headers["location"], groups=["/allowed"])
        u = urlsplit(cb)
        r2 = await harness.client.get(u.path + "?" + u.query)
        assert r2.status_code == 302
        assert r2.headers["location"] == target


async def test_default_return_to(harness):
    r = await _begin_login(harness)
    assert r.status_code == 302
    cb = harness.idp.authorize_callback(r.headers["location"], groups=["/allowed"])
    u = urlsplit(cb)
    r2 = await harness.client.get(u.path + "?" + u.query)
    assert r2.status_code == 302
    assert r2.headers["location"] == "https://testserver/"


async def test_callback_only_get(harness):
    r = await harness.client.post("/api/auth/callback", params={"code": "x", "state": "y"})
    assert r.status_code == 405
    assert r.json()["error"]["code"] == "method_not_allowed"


async def test_logout_requires_csrf_and_is_idempotent(harness):
    r = await _do_login(harness, groups=["/allowed"])
    assert r.status_code == 302
    cookie = harness.client.cookies.get("__Secure-zashd_session")
    assert cookie
    # Missing CSRF → 403, session remains.
    r = await harness.request("POST", "/auth/logout", csrf=False)
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "csrf_failed"
    assert (await harness.client.get("/api/auth/session")).status_code == 200
    # Valid logout → 204, cookie cleared, session revoked.
    r = await harness.request("POST", "/auth/logout")
    assert r.status_code == 204
    assert r.headers["cache-control"] == "no-store"
    set_cookies = r.headers.get_list("set-cookie")
    assert any(c.startswith("__Secure-zashd_session=") and "max-age=0" in c.lower() for c in set_cookies)
    assert (await harness.client.get("/api/auth/session")).status_code == 401
    row = await _session_row(harness, cookie)
    assert row is not None and row.revoked_at is not None
    # Replaying the old cookie on logout is idempotent: 204 without CSRF.
    harness.client.cookies.set("__Secure-zashd_session", cookie, domain="testserver", path="/api")
    r2 = await harness.request("POST", "/auth/logout", csrf=False)
    assert r2.status_code == 204
    # No session at all → idempotent 204 with cookie clearing.
    r3 = await harness.request("POST", "/auth/logout", csrf=False)
    assert r3.status_code == 204


async def test_logout_origin_checks(harness):
    r = await _do_login(harness, groups=["/allowed"])
    assert r.status_code == 302
    r = await harness.request("POST", "/auth/logout", origin="https://evil.example")
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "csrf_failed"
    r = await harness.request("POST", "/auth/logout", origin="null")
    assert r.status_code == 403
    r = await harness.request("POST", "/auth/logout", headers={"Sec-Fetch-Site": "cross-site"}, origin=None)
    assert r.status_code == 403


async def test_session_cookie_rotation_on_relogin(harness):
    r = await _do_login(harness, groups=["/allowed"])
    assert r.status_code == 302
    old = harness.client.cookies.get("__Secure-zashd_session")
    r2 = await _do_login(harness, groups=["/allowed"])
    assert r2.status_code == 302
    new = harness.client.cookies.get("__Secure-zashd_session")
    assert new and new != old
    assert (await harness.client.get("/api/auth/session")).status_code == 200
    old_row = await _session_row(harness, old)
    assert old_row is not None and old_row.revoked_at is not None
