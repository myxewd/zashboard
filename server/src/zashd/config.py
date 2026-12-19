"""zashd configuration models and loader.

YAML keys use kebab-case; Python attributes use snake_case. Secrets are
expanded from environment variables of the form `${NAME}` or
`${NAME:-default}` at load time. Resolved secrets must never be logged.
"""

from __future__ import annotations

import hashlib
import ipaddress
import os
import re
from pathlib import Path
from typing import Any, Literal, Mapping
from urllib.parse import urlsplit, urlunsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator


def to_kebab_case(name: str) -> str:
    """Alias generator for the YAML-facing snake_case field names."""
    return name.replace("_", "-")

SUPPORTED_SCHEMA_VERSION = 1
_ENV_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
_COOKIE_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_GROUP_CLAIM_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")


class ConfigError(ValueError):
    """Raised when configuration cannot be loaded or is invalid."""


class ConfigModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_kebab_case,
        populate_by_name=True,
        extra="forbid",
        str_strip_whitespace=False,
    )


def _expand_env(value: Any, env: Mapping[str, str]) -> Any:
    if isinstance(value, str):
        def repl(match: re.Match[str]) -> str:
            name = match.group(1)
            default = match.group(2)
            if name in env:
                return env[name]
            if default is not None:
                return default
            raise ConfigError(f"environment variable {name} is not set")

        return _ENV_RE.sub(repl, value)
    if isinstance(value, list):
        return [_expand_env(item, env) for item in value]
    if isinstance(value, dict):
        return {key: _expand_env(item, env) for key, item in value.items()}
    return value


def normalize_origin(value: str) -> str:
    """Validate an http(s) origin and return a normalized form without path."""
    raw = value.strip()
    if not raw or raw == "null" or "*" in raw:
        raise ValueError("origin must be a concrete http(s) origin")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw) or "\\" in raw:
        raise ValueError("origin contains forbidden characters")
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("origin must be an absolute http(s) URL")
    if parts.username is not None or parts.password is not None:
        raise ValueError("origin must not contain credentials")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError("origin must not contain a path, query or fragment")
    host = parts.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError("origin has an invalid port") from exc
    if port is None or (parts.scheme == "http" and port == 80) or (parts.scheme == "https" and port == 443):
        netloc = host
    else:
        netloc = f"{host}:{port}"
    return f"{parts.scheme}://{netloc}"


def origin_of_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("not an absolute http(s) URL")
    host = parts.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    port = parts.port
    if port is None or (parts.scheme == "http" and port == 80) or (parts.scheme == "https" and port == 443):
        return f"{parts.scheme}://{host}"
    return f"{parts.scheme}://{host}:{port}"


def validate_http_url(
    value: str,
    *,
    allow_path: bool = True,
    allow_query: bool = False,
    allow_fragment: bool = False,
    field: str = "url",
) -> str:
    raw = value.strip()
    if not raw:
        raise ValueError(f"{field} must not be empty")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw) or "\\" in raw:
        raise ValueError(f"{field} contains forbidden characters")
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"{field} must be an absolute http(s) URL")
    if parts.username is not None or parts.password is not None:
        raise ValueError(f"{field} must not contain credentials")
    try:
        _ = parts.port
    except ValueError as exc:
        raise ValueError(f"{field} has an invalid port") from exc
    if not allow_path and parts.path not in ("", "/"):
        raise ValueError(f"{field} must not contain a path")
    if not allow_query and parts.query:
        raise ValueError(f"{field} must not contain a query")
    if not allow_fragment and parts.fragment:
        raise ValueError(f"{field} must not contain a fragment")
    return raw


def normalize_base_url(value: str, *, field: str = "url") -> str:
    raw = validate_http_url(value, allow_path=True, allow_query=False, allow_fragment=False, field=field)
    parts = urlsplit(raw)
    host = parts.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    port = parts.port
    if port is None or (parts.scheme == "http" and port == 80) or (parts.scheme == "https" and port == 443):
        netloc = host
    else:
        netloc = f"{host}:{port}"
    path = parts.path.rstrip("/")
    return urlunsplit((parts.scheme, netloc, path, "", ""))


def derive_oidc_cookie_name(cookie_name: str, cookie_secure: bool, cookie_path: str) -> str:
    if cookie_name:
        return cookie_name
    base = "zashd_oidc"
    if cookie_secure:
        if cookie_path == "/":
            return f"__Host-{base}"
        return f"__Secure-{base}"
    return base


def _validate_cookie_name(value: str, field: str) -> str:
    if not value or not _COOKIE_NAME_RE.match(value):
        raise ValueError(f"{field} is not a valid cookie name")
    return value


class ServerConfig(ConfigModel):
    listen: str = "0.0.0.0:8787"
    public_url: str
    allowed_origins: list[str] = Field(default_factory=list)
    cookie_path: str | None = None

    @field_validator("listen")
    @classmethod
    def _validate_listen(cls, value: str) -> str:
        raw = value.strip()
        if not raw:
            raise ValueError("listen must not be empty")
        host, sep, port_s = raw.rpartition(":")
        if not sep or not host or not port_s:
            raise ValueError("listen must be host:port")
        try:
            port = int(port_s)
        except ValueError as exc:
            raise ValueError("listen port must be numeric") from exc
        if not (1 <= port <= 65535):
            raise ValueError("listen port out of range")
        return raw

    @field_validator("public_url")
    @classmethod
    def _validate_public_url(cls, value: str) -> str:
        return normalize_base_url(value, field="server.public-url")

    @field_validator("allowed_origins")
    @classmethod
    def _validate_origins(cls, value: list[str]) -> list[str]:
        out: list[str] = []
        for item in value:
            normalized = normalize_origin(item)
            if normalized not in out:
                out.append(normalized)
        return out

    @model_validator(mode="after")
    def _fill_derived(self) -> "ServerConfig":
        public_origin = origin_of_url(self.public_url)
        # The API's own origin must always be accepted for same-origin requests.
        if public_origin not in self.allowed_origins:
            self.allowed_origins.append(public_origin)
        path = urlsplit(self.public_url).path or "/"
        if not path.startswith("/"):
            path = "/" + path
        if self.cookie_path is None:
            self.cookie_path = path
        cp = self.cookie_path.strip()
        if not cp.startswith("/") or "?" in cp or "#" in cp or "\\" in cp:
            raise ValueError("server.cookie-path must be an absolute path without query/fragment")
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cp):
            raise ValueError("server.cookie-path contains forbidden characters")
        if cp != "/":
            cp = cp.rstrip("/")
        if cp != "/" and not (path == cp or path.startswith(cp + "/")):
            raise ValueError("server.cookie-path must be / or a prefix of server.public-url")
        self.cookie_path = cp
        return self

    @property
    def public_origin(self) -> str:
        return origin_of_url(self.public_url)

    @property
    def public_path(self) -> str:
        return urlsplit(self.public_url).path or "/"

    @property
    def default_return_to(self) -> str:
        return self.public_origin + "/"

    @property
    def listen_host(self) -> str:
        return self.listen.rpartition(":")[0]

    @property
    def listen_port(self) -> int:
        return int(self.listen.rpartition(":")[2])


class DatabaseConfig(ConfigModel):
    url: str
    pool_size: int = 5
    echo: bool = False

    @field_validator("url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        raw = value.strip()
        if not raw:
            raise ValueError("database.url must not be empty")
        if not raw.startswith(("postgresql", "sqlite")):
            raise ValueError("database.url must be a postgresql or sqlite SQLAlchemy URL")
        return raw

    @field_validator("pool_size")
    @classmethod
    def _validate_pool(cls, value: int) -> int:
        if value < 1 or value > 100:
            raise ValueError("database.pool-size must be between 1 and 100")
        return value


class SessionConfig(ConfigModel):
    ttl_seconds: int = 28800
    idle_seconds: int = 3600
    cookie_name: str = "zashd_session"
    cookie_secure: bool = True
    cookie_same_site: Literal["lax", "strict"] = "lax"

    @field_validator("ttl_seconds")
    @classmethod
    def _validate_ttl(cls, value: int) -> int:
        if value < 1:
            raise ValueError("session.ttl-seconds must be positive")
        return value

    @field_validator("idle_seconds")
    @classmethod
    def _validate_idle(cls, value: int) -> int:
        if value < 1:
            raise ValueError("session.idle-seconds must be positive")
        return value

    @field_validator("cookie_name")
    @classmethod
    def _validate_cookie_name(cls, value: str) -> str:
        return _validate_cookie_name(value, "session.cookie-name")

    @model_validator(mode="after")
    def _check_idle_vs_ttl(self) -> "SessionConfig":
        if self.idle_seconds > self.ttl_seconds:
            raise ValueError("session.idle-seconds must not exceed session.ttl-seconds")
        return self


class OIDCConfig(ConfigModel):
    issuer: str
    discovery_url: str | None = None
    client_id: str
    client_secret: str
    scopes: list[str] = Field(default_factory=lambda: ["openid", "profile", "email"])
    redirect_url: str | None = None
    authorization_endpoint: str | None = None
    token_endpoint: str | None = None
    jwks_uri: str | None = None
    userinfo_endpoint: str | None = None
    allowed_grp: list[str] = Field(default_factory=list)
    readonly_grp: list[str] = Field(default_factory=list)
    groups_claim: str = "groups"
    leeway_seconds: int = 60
    pkce: bool = True
    token_endpoint_auth_method: str = "client_secret_basic"
    ca_file: str | None = None
    id_token_algs: list[str] | None = None
    transaction_secret: str | None = None
    transaction_cookie_name: str | None = None
    transaction_ttl_seconds: int = 600

    @field_validator("issuer")
    @classmethod
    def _validate_issuer(cls, value: str) -> str:
        raw = validate_http_url(value, allow_path=True, allow_query=False, allow_fragment=False, field="auth.oidc.issuer")
        return raw.rstrip("/")

    @field_validator("discovery_url")
    @classmethod
    def _validate_discovery(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_http_url(value, allow_path=True, allow_query=True, allow_fragment=False, field="auth.oidc.discovery-url")

    @field_validator("ca_file")
    @classmethod
    def _validate_ca_file(cls, value: str | None) -> str | None:
        if value is None:
            return None
        path = Path(value).expanduser()
        if not path.is_file():
            raise ValueError("auth.oidc.ca-file does not exist or is not a file")
        return str(path)

    @field_validator("authorization_endpoint", "token_endpoint", "jwks_uri", "userinfo_endpoint")
    @classmethod
    def _validate_endpoint(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_http_url(value, allow_path=True, allow_query=False, allow_fragment=False, field="auth.oidc endpoint")

    @field_validator("redirect_url")
    @classmethod
    def _validate_redirect(cls, value: str | None) -> str | None:
        if value is None:
            return None
        raw = validate_http_url(value, allow_path=True, allow_query=False, allow_fragment=False, field="auth.oidc.redirect-url")
        return raw.rstrip("/")

    @field_validator("client_id")
    @classmethod
    def _validate_client_id(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("auth.oidc.client-id must not be empty")
        return value.strip()

    @field_validator("client_secret")
    @classmethod
    def _validate_client_secret(cls, value: str) -> str:
        if value == "":
            raise ValueError("auth.oidc.client-secret must not be empty (use env injection)")
        return value

    @field_validator("scopes")
    @classmethod
    def _validate_scopes(cls, value: list[str]) -> list[str]:
        scopes = [item.strip() for item in value if item.strip()]
        if not scopes:
            raise ValueError("auth.oidc.scopes must not be empty")
        if "openid" not in scopes:
            scopes.insert(0, "openid")
        return scopes

    @field_validator("groups_claim")
    @classmethod
    def _validate_groups_claim(cls, value: str) -> str:
        raw = value.strip()
        if not raw or not _GROUP_CLAIM_RE.match(raw):
            raise ValueError("auth.oidc.groups-claim must be a simple claim name")
        return raw

    @field_validator("allowed_grp", "readonly_grp")
    @classmethod
    def _validate_groups(cls, value: list[str]) -> list[str]:
        out: list[str] = []
        for item in value:
            group = item.strip()
            if not group:
                raise ValueError("group names must not be empty")
            if "*" in group:
                raise ValueError("wildcard group names are not supported")
            if group not in out:
                out.append(group)
        return out

    @field_validator("leeway_seconds")
    @classmethod
    def _validate_leeway(cls, value: int) -> int:
        if value < 0 or value > 600:
            raise ValueError("auth.oidc.leeway-seconds must be between 0 and 600")
        return value

    @field_validator("transaction_ttl_seconds")
    @classmethod
    def _validate_tx_ttl(cls, value: int) -> int:
        if value < 1 or value > 3600:
            raise ValueError("auth.oidc.transaction-ttl-seconds must be between 1 and 3600")
        return value

    @field_validator("token_endpoint_auth_method")
    @classmethod
    def _validate_auth_method(cls, value: str) -> str:
        if value not in ("client_secret_basic", "client_secret_post"):
            raise ValueError("token-endpoint-auth-method must be client_secret_basic or client_secret_post")
        return value

    @field_validator("id_token_algs")
    @classmethod
    def _validate_algs(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        algs = [item.strip() for item in value if item.strip()]
        if not algs or any(alg.lower() == "none" for alg in algs):
            raise ValueError("id-token-algs must be a non-empty list and must not include none")
        return algs

    @field_validator("transaction_cookie_name")
    @classmethod
    def _validate_tx_cookie(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_cookie_name(value, "auth.oidc.transaction-cookie-name")

    @model_validator(mode="after")
    def _check_group_config(self) -> "OIDCConfig":
        if not self.pkce:
            raise ValueError("auth.oidc.pkce must be true (PKCE S256 is required)")
        if not self.allowed_grp and not self.readonly_grp:
            raise ValueError("at least one of auth.oidc.allowed-grp or auth.oidc.readonly-grp must be non-empty")
        overlap = set(self.allowed_grp) & set(self.readonly_grp)
        if overlap:
            raise ValueError("auth.oidc.allowed-grp and auth.oidc.readonly-grp must be disjoint")
        if self.discovery_url is None:
            self.discovery_url = self.issuer.rstrip("/") + "/.well-known/openid-configuration"
        return self

    @property
    def effective_discovery_url(self) -> str:
        return self.discovery_url or (self.issuer.rstrip("/") + "/.well-known/openid-configuration")


class AuthConfig(ConfigModel):
    oidc: OIDCConfig


class LimitsConfig(ConfigModel):
    max_total_bytes: int = 2 * 1024 * 1024
    max_value_bytes: int = 512 * 1024
    max_settings_keys: int = 500
    max_key_length: int = 256
    max_request_body_bytes: int = 2621440
    max_backends: int = 100
    max_backend_string_length: int = 2048

    @field_validator("max_total_bytes", "max_value_bytes", "max_settings_keys", "max_key_length", "max_request_body_bytes", "max_backends", "max_backend_string_length")
    @classmethod
    def _positive(cls, value: int) -> int:
        if value < 1:
            raise ValueError("config limits must be positive")
        return value

    @model_validator(mode="after")
    def _consistent(self) -> "LimitsConfig":
        if self.max_value_bytes > self.max_total_bytes:
            raise ValueError("config.max-value-bytes must not exceed config.max-total-bytes")
        if self.max_request_body_bytes < self.max_total_bytes:
            raise ValueError("config.max-request-body-bytes must be at least config.max-total-bytes")
        return self


class ProxyConfig(ConfigModel):
    upstream_url: str | None = None
    connect_timeout_seconds: float = 5.0
    read_timeout_seconds: float = 60.0
    max_body_bytes: int = 32 * 1024 * 1024
    ws_max_message_bytes: int = 16 * 1024 * 1024
    ws_max_lifetime_seconds: int = 900
    ws_check_interval_seconds: float = 15.0
    ws_open_timeout_seconds: float = 10.0

    @field_validator("upstream_url")
    @classmethod
    def _validate_upstream(cls, value: str | None) -> str | None:
        if value is None:
            return None
        raw = validate_http_url(value, allow_path=True, allow_query=False, allow_fragment=False, field="proxy.upstream-url")
        return raw.rstrip("/")

    @field_validator("connect_timeout_seconds", "read_timeout_seconds", "ws_check_interval_seconds", "ws_open_timeout_seconds")
    @classmethod
    def _positive_float(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("timeouts must be positive")
        return value

    @field_validator("max_body_bytes", "ws_max_message_bytes", "ws_max_lifetime_seconds")
    @classmethod
    def _positive_int(cls, value: int) -> int:
        if value < 1:
            raise ValueError("limits must be positive")
        return value


def _parse_allowed_private_network(value: str) -> ipaddress.IPv4Network | ipaddress.IPv6Network:
    """Parse one image-proxy.allowed-private-cidrs entry into a canonical network."""
    raw = value.strip()
    if not raw or "%" in raw:
        raise ValueError("image-proxy.allowed-private-cidrs entries must be IP addresses or CIDR networks")
    try:
        network = ipaddress.ip_network(raw, strict=False)
    except ValueError as exc:
        raise ValueError("image-proxy.allowed-private-cidrs entries must be valid IP addresses or CIDR networks") from exc
    # Treat IPv4-mapped IPv6 entries (e.g. ::ffff:192.168.16.10/128) as their
    # IPv4 equivalents so they match unmapped destination addresses.
    if isinstance(network, ipaddress.IPv6Network) and network.prefixlen >= 96:
        mapped = network.network_address.ipv4_mapped
        if mapped is not None:
            network = ipaddress.IPv4Network((int(mapped), network.prefixlen - 96), strict=False)
    if network.prefixlen == 0:
        raise ValueError("image-proxy.allowed-private-cidrs must not contain /0 prefixes")
    return network


class ImageProxyConfig(ConfigModel):
    enabled: bool = True
    mode: Literal["public", "allowlist"] = "public"
    allowed_hosts: list[str] = Field(default_factory=list)
    allowed_private_cidrs: list[str] = Field(default_factory=list)
    allow_http: bool = False
    allow_svg: bool = False
    max_bytes: int = 5 * 1024 * 1024
    timeout_seconds: float = 10.0
    cache_dir: str | None = None
    cache_max_bytes: int = 256 * 1024 * 1024
    cache_ttl_seconds: int = 86400
    max_url_length: int = 4096
    allow_nonstandard_ports: bool = False
    max_concurrency: int = 8
    rate_limit_per_minute: int = 0

    @field_validator("allowed_hosts")
    @classmethod
    def _validate_hosts(cls, value: list[str]) -> list[str]:
        out: list[str] = []
        for item in value:
            host = item.strip().lower().rstrip(".")
            if not host or "/" in host or ":" in host or " " in host:
                raise ValueError("image-proxy.allowed-hosts entries must be hostnames (optionally *.suffix)")
            if host == "*":
                raise ValueError("image-proxy.allowed-hosts must not contain a bare *")
            if host.startswith("*."):
                if len(host) <= 2 or "*" in host[2:]:
                    raise ValueError("invalid wildcard host entry")
            elif "*" in host:
                raise ValueError("invalid wildcard host entry")
            if host not in out:
                out.append(host)
        return out

    @field_validator("allowed_private_cidrs")
    @classmethod
    def _validate_private_cidrs(cls, value: list[str]) -> list[str]:
        out: list[str] = []
        for item in value:
            network = _parse_allowed_private_network(item)
            normalized = str(network)
            if normalized not in out:
                out.append(normalized)
        return out

    @field_validator("max_bytes", "cache_max_bytes", "cache_ttl_seconds", "max_url_length", "max_concurrency")
    @classmethod
    def _positive_int(cls, value: int) -> int:
        if value < 1:
            raise ValueError("image-proxy limits must be positive")
        return value

    @field_validator("rate_limit_per_minute")
    @classmethod
    def _non_negative(cls, value: int) -> int:
        if value < 0:
            raise ValueError("rate-limit-per-minute must not be negative")
        return value

    @field_validator("timeout_seconds")
    @classmethod
    def _positive_timeout(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("image-proxy.timeout-seconds must be positive")
        return value

    @model_validator(mode="after")
    def _validate_mode(self) -> "ImageProxyConfig":
        if self.mode == "allowlist" and not self.allowed_hosts:
            raise ValueError("image-proxy.mode=allowlist requires non-empty image-proxy.allowed-hosts")
        if self.allowed_private_cidrs and self.mode != "allowlist":
            raise ValueError("image-proxy.allowed-private-cidrs requires image-proxy.mode=allowlist")
        return self


class LoggingConfig(ConfigModel):
    level: Literal["debug", "info", "warning", "error"] = "info"
    format: Literal["json", "text"] = "json"


class AppConfig(ConfigModel):
    devmode: bool = False
    server: ServerConfig
    database: DatabaseConfig
    session: SessionConfig = Field(default_factory=SessionConfig)
    auth: AuthConfig
    proxy: ProxyConfig = Field(default_factory=ProxyConfig)
    image_proxy: ImageProxyConfig = Field(default_factory=ImageProxyConfig)
    config: LimitsConfig = Field(default_factory=LimitsConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)

    @model_validator(mode="after")
    def _validate_related(self) -> "AppConfig":
        oidc = self.auth.oidc
        expected_redirect = self.server.public_url.rstrip("/") + "/auth/callback"
        if oidc.redirect_url is None:
            oidc.redirect_url = expected_redirect
        elif oidc.redirect_url.rstrip("/") != expected_redirect:
            raise ValueError(
                "auth.oidc.redirect-url must equal server.public-url + '/auth/callback'"
            )
        # Cookie prefix rules.
        cookie_name = self.session.cookie_name
        if cookie_name.startswith("__Host-"):
            if not self.session.cookie_secure or self.server.cookie_path != "/":
                raise ValueError("__Host- cookies require cookie-secure=true and cookie-path=/")
        if cookie_name.startswith("__Secure-") and not self.session.cookie_secure:
            raise ValueError("__Secure- cookies require cookie-secure=true")
        tx_cookie = self._effective_tx_cookie_name()
        if tx_cookie.startswith("__Host-"):
            if not self.session.cookie_secure or self.server.cookie_path != "/":
                raise ValueError("__Host- OIDC transaction cookie requires cookie-secure=true and cookie-path=/")
        if tx_cookie.startswith("__Secure-") and not self.session.cookie_secure:
            raise ValueError("__Secure- OIDC transaction cookie requires cookie-secure=true")
        if tx_cookie == cookie_name:
            raise ValueError("OIDC transaction cookie name must differ from the session cookie name")
        # The two role groups are validated in OIDCConfig.
        return self

    def _effective_tx_cookie_name(self) -> str:
        return derive_oidc_cookie_name(
            self.auth.oidc.transaction_cookie_name or "",
            self.session.cookie_secure,
            self.server.cookie_path,
        )

    @property
    def oidc_transaction_cookie_name(self) -> str:
        return self._effective_tx_cookie_name()

    @property
    def oidc_transaction_secret(self) -> str:
        configured = self.auth.oidc.transaction_secret
        if configured:
            return configured
        digest = hashlib.sha256(
            ("zashd-oidc-transaction:" + self.auth.oidc.client_secret).encode("utf-8")
        ).hexdigest()
        return digest

    @property
    def allowed_origins(self) -> list[str]:
        return self.server.allowed_origins


def config_from_dict(data: Mapping[str, Any]) -> AppConfig:
    if not isinstance(data, dict):
        raise ConfigError("configuration root must be a mapping")
    try:
        return AppConfig.model_validate(dict(data))
    except ValidationError as exc:
        # Pydantic messages include field locations and constraints, but not values
        # for secret fields when input is not echoed. Keep messages safe.
        details = []
        for err in exc.errors():
            loc = ".".join(str(part) for part in err.get("loc", ()))
            msg = err.get("msg", "invalid value")
            details.append(f"{loc}: {msg}" if loc else msg)
        raise ConfigError("invalid configuration: " + "; ".join(details)) from exc


def load_config(path: str | os.PathLike[str] | None = None, env: Mapping[str, str] | None = None) -> AppConfig:
    cfg_path = Path(path or os.environ.get("ZASHD_CONFIG") or "config.yaml")
    try:
        text = cfg_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read config file {cfg_path}: {exc.strerror or exc}") from exc
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in config file {cfg_path}") from exc
    if raw is None:
        raw = {}
    env_map = os.environ if env is None else env
    expanded = _expand_env(raw, env_map)
    cfg = config_from_dict(expanded)
    # Operational env overrides that do not change topology or permissions.
    log_level = (env_map.get("ZASHD_LOG_LEVEL") or "").strip().lower()
    if log_level:
        if log_level not in ("debug", "info", "warning", "error"):
            raise ConfigError("ZASHD_LOG_LEVEL must be one of debug, info, warning, error")
        cfg.logging.level = log_level  # type: ignore[assignment]
    log_format = (env_map.get("ZASHD_LOG_FORMAT") or "").strip().lower()
    if log_format:
        if log_format not in ("json", "text"):
            raise ConfigError("ZASHD_LOG_FORMAT must be json or text")
        cfg.logging.format = log_format  # type: ignore[assignment]
    return cfg
