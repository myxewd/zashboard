"""Configuration loader/validation unit tests."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from zashd.config import ConfigError, config_from_dict, load_config, normalize_origin


def minimal_dict() -> dict:
    return {
        "server": {
            "public-url": "https://dash.example.com/api",
            "allowed-origins": ["https://dash.example.com"],
            "cookie-path": "/api",
        },
        "database": {"url": "postgresql+psycopg://zashd:zashd@localhost:5432/zashd"},
        "session": {"cookie-name": "__Secure-zashd_session", "cookie-secure": True},
        "auth": {
            "oidc": {
                "issuer": "https://idp.example.com/realms/main",
                "client-id": "zashboard",
                "client-secret": "secret",
                "allowed-grp": ["/allowed"],
                "readonly-grp": ["/readonly"],
                "redirect-url": "https://dash.example.com/api/auth/callback",
            }
        },
    }


def cfg(**auth_overrides):
    d = minimal_dict()
    d["auth"]["oidc"].update(auth_overrides)
    return d


def test_minimal_defaults_and_derived_values():
    c = config_from_dict(minimal_dict())
    assert c.devmode is False
    assert c.server.public_url == "https://dash.example.com/api"
    assert c.server.cookie_path == "/api"
    assert c.server.allowed_origins == ["https://dash.example.com"]
    assert c.auth.oidc.discovery_url == "https://idp.example.com/realms/main/.well-known/openid-configuration"
    assert c.auth.oidc.redirect_url == "https://dash.example.com/api/auth/callback"
    assert c.oidc_transaction_cookie_name == "__Secure-zashd_oidc"
    assert c.session.cookie_secure is True
    assert c.oidc_transaction_secret and len(c.oidc_transaction_secret) == 64
    assert c.image_proxy.mode == "public"
    assert c.image_proxy.allowed_private_cidrs == []
    assert c.image_proxy.allow_svg is False
    assert c.image_proxy.cache_dir is None
    assert c.config.max_total_bytes == 2 * 1024 * 1024
    assert c.config.max_request_body_bytes >= c.config.max_total_bytes


def test_public_origin_added_to_allowed_origins_and_defaults():
    d = minimal_dict()
    d["server"]["allowed-origins"] = ["https://frontend.example.com"]
    c = config_from_dict(d)
    assert c.server.allowed_origins == ["https://frontend.example.com", "https://dash.example.com"]
    d2 = minimal_dict()
    d2["server"].pop("allowed-origins")
    d2["server"].pop("cookie-path")
    d2["server"]["public-url"] = "https://dash.example.com"
    d2["auth"]["oidc"]["redirect-url"] = "https://dash.example.com/auth/callback"
    c2 = config_from_dict(d2)
    assert c2.server.allowed_origins == ["https://dash.example.com"]
    assert c2.server.cookie_path == "/"
    d2["session"]["cookie-name"] = "__Host-zashd_session"
    c3 = config_from_dict(d2)
    assert c3.oidc_transaction_cookie_name == "__Host-zashd_oidc"


def test_public_url_and_origin_validation():
    for bad in (
        "ftp://dash.example.com/api",
        "https://user:pass@dash.example.com/api",
        "https://dash.example.com/api?x=1",
        "https://dash.example.com/api#frag",
        "/relative",
    ):
        d = minimal_dict()
        d["server"]["public-url"] = bad
        with pytest.raises(ConfigError):
            config_from_dict(d)
    for bad_origin in ("*", "null", "https://dash.example.com/path", "https://*.example.com", "dash.example.com", "http://dash.example.com?x=1"):
        d = minimal_dict()
        d["server"]["allowed-origins"] = [bad_origin]
        with pytest.raises(ConfigError):
            config_from_dict(d)
    # Trailing slash is normalized; default ports are normalized.
    d = minimal_dict()
    d["server"]["public-url"] = "https://DASH.example.com:443/api/"
    c = config_from_dict(d)
    assert c.server.public_url == "https://dash.example.com/api"
    assert normalize_origin("https://DASH.example.com:443") == "https://dash.example.com"
    assert normalize_origin("http://example.com:80") == "http://example.com"
    assert normalize_origin("http://example.com:8080") == "http://example.com:8080"


def test_group_validation():
    for allowed, readonly in (
        ([], []),
        (["/a"], ["/a"]),
        (["*"], []),
        ([], ["/evr/*"]),
        ([""], []),
        (["/a", " /a "], []),  # trimmed duplicate becomes one entry; still valid unless empty
    ):
        d = minimal_dict()
        d["auth"]["oidc"]["allowed-grp"] = allowed
        d["auth"]["oidc"]["readonly-grp"] = readonly
        if allowed == ["/a", " /a "]:
            c = config_from_dict(d)
            assert c.auth.oidc.allowed_grp == ["/a"]
            continue
        with pytest.raises(ConfigError):
            config_from_dict(d)
    # Only readonly is valid.
    d = minimal_dict()
    d["auth"]["oidc"]["allowed-grp"] = []
    d["auth"]["oidc"]["readonly-grp"] = ["/readonly"]
    c = config_from_dict(d)
    assert c.auth.oidc.allowed_grp == [] and c.auth.oidc.readonly_grp == ["/readonly"]


def test_redirect_url_must_match_public_url():
    d = minimal_dict()
    d["auth"]["oidc"]["redirect-url"] = "https://dash.example.com/other/callback"
    with pytest.raises(ConfigError):
        config_from_dict(d)
    d = minimal_dict()
    d["auth"]["oidc"]["redirect-url"] = None
    c = config_from_dict(d)
    assert c.auth.oidc.redirect_url == "https://dash.example.com/api/auth/callback"


def test_cookie_prefix_and_path_rules():
    # __Host- requires Path=/ and secure.
    d = minimal_dict()
    d["session"]["cookie-name"] = "__Host-zashd_session"
    with pytest.raises(ConfigError):
        config_from_dict(d)
    d["server"]["cookie-path"] = "/"
    d["server"]["public-url"] = "https://dash.example.com"
    d["auth"]["oidc"]["redirect-url"] = "https://dash.example.com/auth/callback"
    c = config_from_dict(d)
    assert c.server.cookie_path == "/"
    d["session"]["cookie-secure"] = False
    with pytest.raises(ConfigError):
        config_from_dict(d)
    # __Secure- requires secure.
    d = minimal_dict()
    d["session"]["cookie-name"] = "__Secure-zashd_session"
    d["session"]["cookie-secure"] = False
    with pytest.raises(ConfigError):
        config_from_dict(d)
    # cookie-path must be / or a prefix of public-url's path.
    d = minimal_dict()
    d["server"]["cookie-path"] = "/other"
    with pytest.raises(ConfigError):
        config_from_dict(d)
    d = minimal_dict()
    d["server"]["cookie-path"] = "/"
    assert config_from_dict(d).server.cookie_path == "/"
    # Transaction cookie cannot reuse the session cookie name.
    d = minimal_dict()
    d["auth"]["oidc"]["transaction-cookie-name"] = "__Secure-zashd_session"
    with pytest.raises(ConfigError):
        config_from_dict(d)


def test_image_proxy_config_validation():
    d = minimal_dict()
    d["image-proxy"] = {"mode": "allowlist", "allowed-hosts": []}
    with pytest.raises(ConfigError):
        config_from_dict(d)
    d["image-proxy"] = {"mode": "allowlist", "allowed-hosts": ["*.example.com", "cdn.example.com"]}
    c = config_from_dict(d)
    assert c.image_proxy.mode == "allowlist"
    for bad_hosts in (["*"], ["https://example.com"], ["example.com/path"], ["foo*bar.com"], [""]):
        d["image-proxy"] = {"mode": "public", "allowed-hosts": bad_hosts}
        with pytest.raises(ConfigError):
            config_from_dict(d)
    d = minimal_dict()
    d["image-proxy"] = {"mode": "bogus"}
    with pytest.raises(ConfigError):
        config_from_dict(d)


def test_image_proxy_allowed_private_cidrs_validation():
    # Bare IPs become /32 or /128; host bits are masked; duplicates (including
    # IPv4-mapped IPv6 forms) are removed; canonical networks are stored.
    d = minimal_dict()
    d["image-proxy"] = {
        "mode": "allowlist",
        "allowed-hosts": ["static.coxre.net"],
        "allowed-private-cidrs": [
            "192.168.16.10/32",
            "192.168.16.10",
            "192.168.16.10/24",
            "10.0.0.0/8",
            "fd00::/8",
            "::ffff:192.168.16.10/128",
        ],
    }
    c = config_from_dict(d)
    assert c.image_proxy.allowed_private_cidrs == [
        "192.168.16.10/32",
        "192.168.16.0/24",
        "10.0.0.0/8",
        "fd00::/8",
    ]
    # Empty is valid in the default public mode.
    d = minimal_dict()
    d["image-proxy"] = {"mode": "public", "allowed-private-cidrs": []}
    assert config_from_dict(d).image_proxy.allowed_private_cidrs == []
    # Malformed entries, scope IDs and /0 prefixes (including mapped /96) are rejected.
    for bad in (
        "not-a-cidr",
        "192.168.16.10/33",
        "300.1.2.3/32",
        "",
        "   ",
        "fd00::1%eth0",
        "0.0.0.0/0",
        "::/0",
        "::ffff:0:0/96",
        "192.168.16.10/32,bad",
        "192.168.16.10/32",
    ):
        d = minimal_dict()
        d["image-proxy"] = {
            "mode": "allowlist",
            "allowed-hosts": ["static.coxre.net"],
            "allowed-private-cidrs": bad,
        }
        with pytest.raises(ConfigError):
            config_from_dict(d)
    # Non-empty allowed-private-cidrs is only valid in allowlist mode, which
    # still requires a non-empty allowed-hosts list.
    for image_cfg in (
        {"allowed-private-cidrs": ["192.168.16.10/32"]},
        {"mode": "public", "allowed-private-cidrs": ["192.168.16.10/32"]},
        {"mode": "allowlist", "allowed-hosts": [], "allowed-private-cidrs": ["192.168.16.10/32"]},
    ):
        d = minimal_dict()
        d["image-proxy"] = image_cfg
        with pytest.raises(ConfigError):
            config_from_dict(d)


def test_misc_validation():
    d = minimal_dict()
    d["auth"]["oidc"]["pkce"] = False
    with pytest.raises(ConfigError):
        config_from_dict(d)
    d = minimal_dict()
    d["auth"]["oidc"]["client-secret"] = ""
    with pytest.raises(ConfigError):
        config_from_dict(d)
    d = minimal_dict()
    d["database"]["url"] = "mysql://x/y"
    with pytest.raises(ConfigError):
        config_from_dict(d)
    d = minimal_dict()
    d["devmode"] = "not-a-bool"
    with pytest.raises(ConfigError):
        config_from_dict(d)
    d = minimal_dict()
    d["unknown"] = 1
    with pytest.raises(ConfigError):
        config_from_dict(d)
    # session idle must not exceed ttl.
    d = minimal_dict()
    d["session"].update({"ttl-seconds": 100, "idle-seconds": 200})
    with pytest.raises(ConfigError):
        config_from_dict(d)


def test_env_expansion_and_env_overrides(tmp_path, monkeypatch):
    raw = {
        "server": {
            "public-url": "https://dash.example.com/api",
            "allowed-origins": ["https://dash.example.com"],
            "cookie-path": "/api",
        },
        "database": {"url": "${TEST_DB_URL}"},
        "session": {"cookie-name": "__Secure-zashd_session"},
        "auth": {
            "oidc": {
                "issuer": "https://idp.example.com/realms/main",
                "client-id": "zashboard",
                "client-secret": "${TEST_CLIENT_SECRET}",
                "allowed-grp": ["/allowed"],
                "redirect-url": "https://dash.example.com/api/auth/callback",
                "transaction-secret": "${TEST_TX_SECRET:-}",
            }
        },
        "logging": {"level": "info", "format": "json"},
    }
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ConfigError) as exc:
        load_config(cfg_path, env={})
    assert "is not set" in str(exc.value)
    assert "TEST_" in str(exc.value)
    env = {
        "TEST_DB_URL": "postgresql+psycopg://u:p@localhost/db",
        "TEST_CLIENT_SECRET": "s3cret",
        "TEST_TX_SECRET": "",
        "ZASHD_LOG_LEVEL": "debug",
    }
    c = load_config(cfg_path, env=env)
    assert c.database.url == "postgresql+psycopg://u:p@localhost/db"
    assert c.auth.oidc.client_secret == "s3cret"
    assert c.auth.oidc.transaction_secret in ("", None)
    assert c.logging.level == "debug"
    # Derived fallback secret because the configured transaction secret is empty.
    assert c.oidc_transaction_secret and len(c.oidc_transaction_secret) == 64
    # Explicit transaction secret is used verbatim.
    env2 = dict(env)
    env2["TEST_TX_SECRET"] = "tx-explicit"
    c2 = load_config(cfg_path, env=env2)
    assert c2.oidc_transaction_secret == "tx-explicit"
    # Invalid env log level fails.
    env3 = dict(env)
    env3["ZASHD_LOG_LEVEL"] = "verbose"
    with pytest.raises(ConfigError):
        load_config(cfg_path, env=env3)
    # Missing default with no env: TEST_TRANSACTION required if no default.
    raw2 = copy.deepcopy(raw)
    raw2["auth"]["oidc"]["transaction-secret"] = "${REQUIRED_TX}"
    (tmp_path / "config2.yaml").write_text(yaml.safe_dump(raw2), encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(tmp_path / "config2.yaml", env=env)


def test_example_config_loads_with_expected_env(monkeypatch):
    example = Path(__file__).resolve().parent.parent / "config.example.yaml"
    assert example.is_file()
    env = {
        "ZASHD_DATABASE_URL": "postgresql+psycopg://zashd:zashd@postgres:5432/zashd",
        "ZASHD_OIDC_CLIENT_SECRET": "example-secret",
        "ZASHD_OIDC_TRANSACTION_SECRET": "",
    }
    c = load_config(example, env=env)
    assert c.devmode is False
    assert c.server.public_url == "https://clash.lab.coxre.net/api"
    assert c.server.cookie_path == "/api"
    assert c.auth.oidc.allowed_grp == ["/evr/zashd-lab"]
    assert c.auth.oidc.readonly_grp == ["/evr/zashd-lab-readonly"]
    assert c.oidc_transaction_cookie_name == "__Secure-zashd_oidc"
    assert c.image_proxy.cache_dir == "/var/cache/zashd/images"
    assert c.image_proxy.mode == "public"
    assert c.image_proxy.allowed_private_cidrs == []
