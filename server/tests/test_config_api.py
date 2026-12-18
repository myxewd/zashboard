"""Config API, validation, password semantics and optimistic concurrency tests."""

from __future__ import annotations

import asyncio
import json

import pytest

from conftest import make_backend, make_harness


async def _writer(h):
    r = await h.login(groups=["/allowed"])
    assert r.status_code == 302, r.text
    return r


async def _reader(h):
    r = await h.login(groups=["/readonly"])
    assert r.status_code == 302, r.text
    return r


FULL = {
    "schemaVersion": 1,
    "settings": {"config/language": "en-US", "config/custom-background-image": "https://example.com/bg.jpg"},
    "backends": [
        {
            "uuid": "b1",
            "type": "clash",
            "protocol": "https",
            "host": "mihomo.example.com",
            "port": "9090",
            "secondaryPath": "/ctl",
            "password": "token-1",
            "username": "user-1",
            "label": "Primary",
            "disableUpgradeCore": True,
            "disableTunMode": False,
        }
    ],
    "activeUuid": "b1",
}


async def test_unauthenticated_config_401_and_no_store(harness):
    for method in ("GET", "PUT"):
        r = await harness.request(method, "/config", json={} if method == "PUT" else None)
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "unauthenticated"
        assert r.headers["cache-control"] == "no-store"


async def test_initial_get_config(harness):
    await _writer(harness)
    r = await harness.request("GET", "/config")
    assert r.status_code == 200
    body = r.json()
    assert body == {
        "schemaVersion": 1,
        "revision": 0,
        "configured": False,
        "settings": {},
        "backends": [],
        "activeUuid": "",
        "updatedAt": body["updatedAt"],
        "updatedBy": {"sub": None, "name": None},
    }
    assert r.headers["etag"] == '"0"'
    assert r.headers["cache-control"] == "no-store"


async def test_browser_full_replace_and_redaction(harness):
    await _writer(harness)
    r = await harness.request("PUT", "/config", json=FULL)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["revision"] == 1
    assert body["configured"] is True
    assert body["activeUuid"] == "b1"
    assert r.headers["etag"] == '"1"'
    assert body["updatedBy"] == {"sub": "user-1", "name": "Test User"}
    backend = body["backends"][0]
    assert "password" not in backend
    assert backend["hasPassword"] is True
    assert backend["username"] == "user-1"
    assert backend["label"] == "Primary"
    assert backend["disableUpgradeCore"] is True
    assert backend["disableTunMode"] is False
    assert backend["secondaryPath"] == "/ctl"
    # Stored password is intact server-side.
    snap = await harness.app.state.config_store.get_snapshot()
    assert snap.backends[0]["password"] == "token-1"
    # GET returns the same redacted shape.
    g = await harness.request("GET", "/config")
    assert g.status_code == 200
    assert g.json()["backends"] == body["backends"]
    assert g.headers["etag"] == '"1"'


async def test_browser_full_replace_requires_all_fields(harness):
    await _writer(harness)
    for payload in (
        {"schemaVersion": 1, "settings": {}, "backends": []},
        {"schemaVersion": 1, "settings": {}, "activeUuid": ""},
        {"schemaVersion": 1, "backends": [], "activeUuid": ""},
    ):
        r = await harness.request("PUT", "/config", json=payload)
        assert r.status_code == 400, r.text
        assert r.json()["error"]["code"] == "if_match_required"


async def test_if_match_required_for_partial_updates(harness):
    await _writer(harness)
    r = await harness.request("PUT", "/config", json={"schemaVersion": 1, "settings": {"config/language": "zh-CN"}})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "if_match_required"


async def test_if_match_partial_and_stale_conflict(harness):
    await _writer(harness)
    r = await harness.request("PUT", "/config", json=FULL)
    assert r.status_code == 200
    # settings-only autosave with correct revision preserves backends.
    r = await harness.request(
        "PUT",
        "/config",
        json={"schemaVersion": 1, "settings": {"config/language": "zh-CN"}},
        headers={"If-Match": '"1"'},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["revision"] == 2
    assert body["settings"] == {"config/language": "zh-CN"}
    assert body["activeUuid"] == "b1"
    assert body["backends"][0]["hasPassword"] is True
    # Stale If-Match gets 409 + current ETag, no mutation.
    r = await harness.request(
        "PUT",
        "/config",
        json={"schemaVersion": 1, "settings": {"config/language": "ru-RU"}},
        headers={"If-Match": '"1"'},
    )
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "revision_conflict"
    assert r.headers["etag"] == '"2"'
    g = await harness.request("GET", "/config")
    assert g.json()["settings"] == {"config/language": "zh-CN"}


async def test_malformed_if_match_and_json(harness):
    await _writer(harness)
    for bad in ("1", '"abc"', 'W/"1"', "*"):
        r = await harness.request("PUT", "/config", json={"schemaVersion": 1}, headers={"If-Match": bad})
        assert r.status_code == 400, (bad, r.text)
        assert r.json()["error"]["code"] == "invalid_if_match"
    r = await harness.request(
        "PUT",
        "/config",
        content=b"{not-json",
        headers={"Content-Type": "application/json", "If-Match": '"0"'},
    )
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "invalid_json"
    r = await harness.request(
        "PUT",
        "/config",
        content=b"{}",
        headers={"Content-Type": "text/plain", "If-Match": '"0"'},
    )
    assert r.status_code == 415


async def test_reader_is_read_only(harness):
    await _writer(harness)
    await harness.request("PUT", "/config", json=FULL)
    r = await harness.request("POST", "/auth/logout")
    assert r.status_code == 204
    await _reader(harness)
    g = await harness.request("GET", "/config")
    assert g.status_code == 200
    r = await harness.request("PUT", "/config", json={"schemaVersion": 1, "settings": {"config/language": "x"}}, headers={"If-Match": '"1"'})
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "read_only"
    # Even with missing CSRF, auth order yields csrf_failed before read_only.
    r = await harness.request("PUT", "/config", json={"schemaVersion": 1}, csrf=False, headers={"If-Match": '"1"'})
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "csrf_failed"
    s = await harness.session()
    assert s.json()["role"] == "reader"
    assert s.json()["capabilities"] == {"writeConfig": False, "writeMihomo": False}


async def test_writer_devmode_false_config_read_only(tmp_path, fake_idp):
    async with make_harness(tmp_path, fake_idp, overrides={"devmode": False}) as h:
        await _writer(h)
        r = await h.request("PUT", "/config", json=FULL)
        assert r.status_code == 403
        assert r.json()["error"]["code"] == "read_only"
        s = await h.session()
        assert s.json()["role"] == "writer"
        assert s.json()["devmode"] is False
        assert s.json()["capabilities"] == {"writeConfig": False, "writeMihomo": True}
        g = await h.request("GET", "/config")
        assert g.status_code == 200
        assert g.json()["configured"] is False


async def test_reader_devmode_true_still_read_only(harness):
    await _reader(harness)
    s = await harness.session()
    assert s.json()["devmode"] is True
    assert s.json()["capabilities"]["writeConfig"] is False
    r = await harness.request("PUT", "/config", json=FULL)
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "read_only"


async def test_password_preserve_set_clear_and_new_uuid(harness):
    await _writer(harness)
    base = {
        "schemaVersion": 1,
        "settings": {},
        "backends": [make_backend(None, uuid="b1", password="secret-1") | {"port": "9090", "host": "mihomo.example.com"}],
        "activeUuid": "b1",
    }
    r = await harness.request("PUT", "/config", json=base)
    assert r.status_code == 200, r.text
    rev = r.json()["revision"]
    # Omit password for existing uuid: preserved; add a new uuid without password: empty; hasPassword ignored.
    b1 = make_backend(None, uuid="b1", port="9090", host="mihomo.example.com")
    del b1["password"]
    b1["hasPassword"] = False
    b2 = make_backend(None, uuid="b2", port="9091", host="mihomo.example.com")
    del b2["password"]
    b2["hasPassword"] = True
    payload = {"schemaVersion": 1, "backends": [b1, b2], "activeUuid": "b2"}
    r = await harness.request("PUT", "/config", json=payload, headers={"If-Match": f'"{rev}"'})
    assert r.status_code == 200, r.text
    rev = r.json()["revision"]
    snap = await harness.app.state.config_store.get_snapshot()
    assert snap.backends[0]["password"] == "secret-1"
    assert snap.backends[1]["password"] == ""
    assert snap.active_uuid == "b2"
    # Explicit null also preserves; explicit empty string clears; explicit string sets.
    b1["password"] = None
    b2["password"] = ""
    r = await harness.request("PUT", "/config", json={"schemaVersion": 1, "backends": [b1, b2]}, headers={"If-Match": f'"{rev}"'})
    assert r.status_code == 200, r.text
    rev = r.json()["revision"]
    snap = await harness.app.state.config_store.get_snapshot()
    assert snap.backends[0]["password"] == "secret-1"
    assert snap.backends[1]["password"] == ""
    b2["password"] = "new-secret"
    r = await harness.request("PUT", "/config", json={"schemaVersion": 1, "backends": [b1, b2]}, headers={"If-Match": f'"{rev}"'})
    assert r.status_code == 200, r.text
    rev = r.json()["revision"]
    snap = await harness.app.state.config_store.get_snapshot()
    assert snap.backends[1]["password"] == "new-secret"
    assert r.json()["backends"][1]["hasPassword"] is True
    b2["password"] = ""
    r = await harness.request("PUT", "/config", json={"schemaVersion": 1, "backends": [b1, b2]}, headers={"If-Match": f'"{rev}"'})
    assert r.status_code == 200, r.text
    snap = await harness.app.state.config_store.get_snapshot()
    assert snap.backends[1]["password"] == ""
    assert r.json()["backends"][1]["hasPassword"] is False


async def test_active_uuid_rules(harness):
    await _writer(harness)
    b1 = make_backend(None, uuid="b1", host="mihomo.example.com", port="9090")
    b2 = make_backend(None, uuid="b2", host="mihomo.example.com", port="9091")
    r = await harness.request("PUT", "/config", json={"schemaVersion": 1, "settings": {}, "backends": [b1, b2], "activeUuid": "b1"})
    assert r.status_code == 200, r.text
    rev = r.json()["revision"]
    # Omit activeUuid while keeping active: preserved.
    r = await harness.request("PUT", "/config", json={"schemaVersion": 1, "backends": [b1, b2]}, headers={"If-Match": f'"{rev}"'})
    assert r.status_code == 200
    assert r.json()["activeUuid"] == "b1"
    rev = r.json()["revision"]
    # Remove active backend without specifying a new active → 422.
    r = await harness.request("PUT", "/config", json={"schemaVersion": 1, "backends": [b2]}, headers={"If-Match": f'"{rev}"'})
    assert r.status_code == 422
    assert "activeUuid" in r.json()["error"]["message"]
    # Unknown active → 422.
    r = await harness.request("PUT", "/config", json={"schemaVersion": 1, "activeUuid": "nope"}, headers={"If-Match": f'"{rev}"'})
    assert r.status_code == 422
    # Switch active only → 200.
    r = await harness.request("PUT", "/config", json={"schemaVersion": 1, "activeUuid": "b2"}, headers={"If-Match": f'"{rev}"'})
    assert r.status_code == 200
    assert r.json()["activeUuid"] == "b2"
    rev = r.json()["revision"]
    # Remove active while explicitly selecting remaining active → 200.
    r = await harness.request("PUT", "/config", json={"schemaVersion": 1, "backends": [b2], "activeUuid": "b2"}, headers={"If-Match": f'"{rev}"'})
    assert r.status_code == 200
    rev = r.json()["revision"]
    # Empty backends with omitted active → auto-cleared, configured false.
    r = await harness.request("PUT", "/config", json={"schemaVersion": 1, "backends": []}, headers={"If-Match": f'"{rev}"'})
    assert r.status_code == 200, r.text
    assert r.json()["activeUuid"] == ""
    assert r.json()["configured"] is False
    rev = r.json()["revision"]
    # Empty backends with non-empty active → 422.
    r = await harness.request("PUT", "/config", json={"schemaVersion": 1, "backends": [], "activeUuid": "b1"}, headers={"If-Match": f'"{rev}"'})
    assert r.status_code == 422


async def test_backend_optional_fields_and_unknown_fields(harness):
    await _writer(harness)
    backend = make_backend(None, uuid="b1", host="mihomo.example.com", port="9090")
    backend.update({"username": "u", "disableUpgradeCore": True, "disableTunMode": True, "secondaryPath": "/x"})
    r = await harness.request("PUT", "/config", json={"schemaVersion": 1, "settings": {}, "backends": [backend], "activeUuid": "b1"})
    assert r.status_code == 200, r.text
    b = r.json()["backends"][0]
    assert (b["username"], b["disableUpgradeCore"], b["disableTunMode"], b["secondaryPath"]) == ("u", True, True, "/x")
    rev = r.json()["revision"]
    bad = dict(backend, extraField="nope")
    r = await harness.request("PUT", "/config", json={"schemaVersion": 1, "backends": [bad]}, headers={"If-Match": f'"{rev}"'})
    assert r.status_code == 422
    assert "unknown field" in r.json()["error"]["message"]
    bad = dict(backend)
    bad["uuid"] = "b1"
    r2 = await harness.request("PUT", "/config", json={"schemaVersion": 1, "backends": [bad, bad]}, headers={"If-Match": f'"{rev}"'})
    assert r2.status_code == 422
    for field, value in (("port", "70000"), ("port", "abc"), ("protocol", "ftp"), ("type", "singbox"), ("host", "bad/host"), ("host", "") ):
        bad = dict(backend, **{field: value})
        r = await harness.request("PUT", "/config", json={"schemaVersion": 1, "backends": [bad]}, headers={"If-Match": f'"{rev}"'})
        assert r.status_code == 422, (field, value, r.text)


async def test_settings_validation_and_image_urls(harness):
    await _writer(harness)
    r = await harness.request("PUT", "/config", json=FULL)
    rev = r.json()["revision"]
    for bad_settings in (
        {"setup/api-list": "[]"},
        {"cache/foo": "x"},
        {"other": "x"},
        {"config/x": 123},
        {"config/x": None},
        {"config/": "x"},
        {"config/bad key": "x"},
        {"config/custom-background-image": "data:image/png;base64,AAAA"},
        {"config/custom-background-image": "local-image-123"},
        {"config/custom-background-image": "ftp://example.com/a.png"},
        {"config/custom-background-image": "javascript:alert(1)"},
        {"config/custom-background-image": "https://user:pass@example.com/a.png"},
        {"config/icon-reflect-list": "not-json"},
        {"config/icon-reflect-list": "{}"},
        {"config/icon-reflect-list": json.dumps([{"name": "g", "uuid": "u", "icon": "data:image/svg+xml,<svg/>"}])},
        {"config/icon-reflect-list": json.dumps([{"name": "g", "uuid": "u", "icon": "local-image-1"}])},
        {"config/icon-reflect-list": json.dumps([{"name": "g", "uuid": "u"}])},
    ):
        r = await harness.request("PUT", "/config", json={"schemaVersion": 1, "settings": bad_settings}, headers={"If-Match": f'"{rev}"'})
        assert r.status_code == 422, (bad_settings, r.text)
        assert r.json()["error"]["code"] == "validation_error"
    # Valid image URLs and unknown config/* keys are accepted.
    good = {
        "config/custom-background-image": "https://example.com/bg.jpg?v=1",
        "config/icon-reflect-list": json.dumps([{"name": "g", "uuid": "u", "icon": "https://example.com/icon.png"}]),
        "config/new-future-setting": "opaque-string",
    }
    r = await harness.request("PUT", "/config", json={"schemaVersion": 1, "settings": good}, headers={"If-Match": f'"{rev}"'})
    assert r.status_code == 200, r.text
    assert r.json()["settings"] == good
    rev = r.json()["revision"]
    # Empty background is allowed; omitted settings preserve existing values.
    r = await harness.request("PUT", "/config", json={"schemaVersion": 1, "settings": {"config/custom-background-image": ""}}, headers={"If-Match": f'"{rev}"'})
    assert r.status_code == 200, r.text
    assert r.json()["settings"]["config/custom-background-image"] == ""
    # Unknown top-level fields rejected; schemaVersion mandatory.
    r = await harness.request("PUT", "/config", json={"schemaVersion": 1, "extra": 1}, headers={"If-Match": f'"{rev}"'})
    assert r.status_code == 422
    r = await harness.request("PUT", "/config", json={"settings": {}}, headers={"If-Match": f'"{rev}"'})
    assert r.status_code == 422
    r = await harness.request("PUT", "/config", json={"schemaVersion": 2, "settings": {}}, headers={"If-Match": f'"{rev}"'})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "unsupported_schema"


async def test_size_and_count_limits(tmp_path, fake_idp):
    async with make_harness(
        tmp_path,
        fake_idp,
        overrides={"config": {"max-value-bytes": 64, "max-total-bytes": 200, "max-settings-keys": 3, "max-request-body-bytes": 400}},
    ) as h:
        await _writer(h)
        r = await h.request("PUT", "/config", json={"schemaVersion": 1, "settings": {"config/a": "x" * 65}}, headers={"If-Match": '"0"'})
        assert r.status_code == 422, r.text
        r = await h.request("PUT", "/config", json={"schemaVersion": 1, "settings": {f"config/k{i}": "x" for i in range(4)}}, headers={"If-Match": '"0"'})
        assert r.status_code == 422, r.text
        r = await h.request("PUT", "/config", json={"schemaVersion": 1, "settings": {"config/a": "x" * 60, "config/b": "y" * 60, "config/c": "z" * 60}}, headers={"If-Match": '"0"'})
        assert r.status_code == 413, r.text
        assert r.json()["error"]["code"] == "payload_too_large"
        r = await h.request("PUT", "/config", content=b'{"schemaVersion":1,"settings":{"config/a":"' + b"x" * 500 + b'"}}', headers={"Content-Type": "application/json", "If-Match": '"0"'})
        assert r.status_code == 413, r.text
        assert r.json()["error"]["code"] == "payload_too_large"


async def test_concurrent_if_match_one_wins(harness):
    await _writer(harness)
    r = await harness.request("PUT", "/config", json=FULL)
    assert r.status_code == 200
    token = await harness.csrf_token()

    async def put(lang):
        return await harness.request(
            "PUT",
            "/config",
            json={"schemaVersion": 1, "settings": {"config/language": lang}},
            csrf=token,
            headers={"If-Match": '"1"'},
        )

    results = await asyncio.gather(put("zh-CN"), put("ru-RU"))
    codes = sorted(r.status_code for r in results)
    assert codes == [200, 409], [(r.status_code, r.text) for r in results]
    g = await harness.request("GET", "/config")
    assert g.json()["revision"] == 2
    assert g.json()["settings"]["config/language"] in ("zh-CN", "ru-RU")


async def test_settings_can_be_cleared_and_backends_preserved(harness):
    await _writer(harness)
    r = await harness.request("PUT", "/config", json=FULL)
    rev = r.json()["revision"]
    r = await harness.request("PUT", "/config", json={"schemaVersion": 1, "settings": {}}, headers={"If-Match": f'"{rev}"'})
    assert r.status_code == 200
    assert r.json()["settings"] == {}
    assert r.json()["backends"][0]["uuid"] == "b1"
    assert r.json()["configured"] is True


async def test_origin_csrf_and_method_checks(harness):
    await _writer(harness)
    # Missing CSRF → 403 csrf_failed.
    r = await harness.request("PUT", "/config", json=FULL, csrf=False)
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "csrf_failed"
    # Wrong CSRF → 403.
    r = await harness.request("PUT", "/config", json=FULL, csrf="wrong")
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "csrf_failed"
    # Disallowed Origin → 403.
    r = await harness.request("PUT", "/config", json=FULL, origin="https://evil.example")
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "csrf_failed"
    # Origin null → 403.
    r = await harness.request("PUT", "/config", json=FULL, origin="null")
    assert r.status_code == 403
    # No Origin but valid CSRF → allowed (non-browser / same-origin).
    r = await harness.request("PUT", "/config", json=FULL, origin=None)
    assert r.status_code == 200, r.text
