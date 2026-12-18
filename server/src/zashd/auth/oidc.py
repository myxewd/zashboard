"""Keycloak OIDC integration built on Authlib (discovery + explicit overrides).

Only the ID token groups claim is used for authorisation. Access tokens, refresh
tokens and ID tokens are never persisted or logged.
"""

from __future__ import annotations

import logging
import ssl
from dataclasses import dataclass
from typing import Any

import httpx
from authlib.common.errors import AuthlibBaseError
from authlib.integrations.base_client import OAuthError
from authlib.integrations.starlette_client import OAuth
from fastapi import Request
from fastapi.responses import RedirectResponse

from ..config import AppConfig

logger = logging.getLogger("zashd.oidc")


class OIDCError(Exception):
    """Base class for OIDC integration errors. Message must be safe to log."""


class OIDCMetadataError(OIDCError):
    """Discovery metadata missing or inconsistent (e.g. issuer mismatch)."""


class OIDCClaimsError(OIDCError):
    """ID token claims are missing or malformed for our purposes."""


@dataclass
class Identity:
    subject: str
    username: str | None
    display_name: str | None
    email: str | None
    groups: list[str]


def _string_claim(userinfo: Any, key: str) -> str | None:
    value = userinfo.get(key)
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return None


class OIDCService:
    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.oidc = config.auth.oidc
        # Reuse one SSL context across Authlib's short-lived HTTP clients. Without
        # this, httpx builds a fresh default SSL context per request (slow on
        # Windows) and custom CA configuration would be harder.
        try:
            self._ssl_context = (
                ssl.create_default_context(cafile=self.oidc.ca_file)
                if self.oidc.ca_file
                else ssl.create_default_context()
            )
        except (OSError, ssl.SSLError) as exc:
            raise OIDCMetadataError("could not configure TLS verification for the identity provider") from exc
        self.oauth = OAuth()
        self.client = self.oauth.register(
            name="keycloak",
            client_id=self.oidc.client_id,
            client_secret=self.oidc.client_secret,
            server_metadata_url=self.oidc.effective_discovery_url,
            authorize_url=self.oidc.authorization_endpoint,
            access_token_url=self.oidc.token_endpoint,
            jwks_uri=self.oidc.jwks_uri,
            userinfo_endpoint=self.oidc.userinfo_endpoint,
            issuer=self.oidc.issuer,
            client_kwargs={
                "scope": " ".join(self.oidc.scopes),
                "code_challenge_method": "S256",
                "token_endpoint_auth_method": self.oidc.token_endpoint_auth_method,
                "verify": self._ssl_context,
                "timeout": 15.0,
            },
        )
        self._patch_metadata()

    def _patch_metadata(self) -> None:
        """Apply explicit endpoint overrides and pin the configured issuer.

        Authlib's built-in discovery merges metadata after registration kwargs,
        so explicit overrides are re-applied here; the ID token iss claim is
        pinned to the configured issuer rather than whatever discovery returns.
        """
        original = self.client.load_server_metadata
        cfg = self.oidc

        async def load_server_metadata():
            metadata = await original()
            discovered_issuer = metadata.get("issuer")
            if not isinstance(discovered_issuer, str) or not discovered_issuer.strip():
                raise OIDCMetadataError("discovery document is missing issuer")
            if discovered_issuer.strip().rstrip("/") != cfg.issuer:
                raise OIDCMetadataError("discovery issuer does not match configured issuer")
            metadata["issuer"] = cfg.issuer
            if cfg.authorization_endpoint:
                metadata["authorization_endpoint"] = cfg.authorization_endpoint
            if cfg.token_endpoint:
                metadata["token_endpoint"] = cfg.token_endpoint
            if cfg.jwks_uri:
                metadata["jwks_uri"] = cfg.jwks_uri
            if cfg.userinfo_endpoint:
                metadata["userinfo_endpoint"] = cfg.userinfo_endpoint
            if cfg.id_token_algs:
                metadata["id_token_signing_alg_values_supported"] = list(cfg.id_token_algs)
            return metadata

        self.client.load_server_metadata = load_server_metadata  # type: ignore[method-assign]

    async def login_redirect(self, request: Request, *, return_to: str, prompt_login: bool) -> RedirectResponse:
        request.session["return_to"] = return_to
        kwargs: dict[str, Any] = {"response_mode": "query"}
        if prompt_login:
            kwargs["prompt"] = "login"
        return await self.client.authorize_redirect(request, self.oidc.redirect_url, **kwargs)

    async def exchange_code(self, request: Request) -> dict[str, Any]:
        # Authlib's default ID-token claim options only pin iss (and validate
        # azp), so the audience membership required by OIDC Core 3.1.3.7 must be
        # supplied explicitly. A fresh dict is passed per call (Authlib pops
        # validate hooks from shared options dicts; see GHSA-j9px-qhmf-w8c3).
        claims_options = {
            "iss": {"values": [self.oidc.issuer]},
            "aud": {"values": [self.oidc.client_id]},
        }
        token = await self.client.authorize_access_token(
            request,
            leeway=self.oidc.leeway_seconds,
            claims_options=claims_options,
        )
        if not isinstance(token, dict):
            raise OIDCClaimsError("token response was not an object")
        return token

    def pop_return_to(self, request: Request) -> str | None:
        value = request.session.pop("return_to", None)
        if isinstance(value, str):
            return value
        return None

    def clear_transaction(self, request: Request) -> None:
        request.session.clear()

    def extract_identity(self, token: dict[str, Any]) -> Identity:
        # userinfo is populated by Authlib only after ID token validation.
        if "id_token" not in token or not token.get("id_token"):
            raise OIDCClaimsError("token response did not include an ID token")
        userinfo = token.get("userinfo")
        if userinfo is None:
            raise OIDCClaimsError("ID token claims were not validated")
        sub = userinfo.get("sub")
        if not isinstance(sub, str) or not sub.strip():
            raise OIDCClaimsError("ID token is missing subject")
        subject = sub.strip()
        raw_groups = userinfo.get(self.oidc.groups_claim)
        groups: list[str] = []
        # The claim must be an array of strings. Anything else (missing, string,
        # object, array with non-string entries) yields no groups -> forbidden.
        if isinstance(raw_groups, list) and all(isinstance(item, str) for item in raw_groups):
            for item in raw_groups:
                group = item.strip()
                if group and group not in groups:
                    groups.append(group)
        # Missing/empty/non-array group claims yield no role -> forbidden page.
        username = _string_claim(userinfo, "preferred_username")
        email = _string_claim(userinfo, "email")
        display_name = _string_claim(userinfo, "name") or username or email or subject
        return Identity(
            subject=subject,
            username=username,
            display_name=display_name,
            email=email,
            groups=groups,
        )


def is_oauth_error(exc: BaseException) -> bool:
    return isinstance(exc, (OAuthError, AuthlibBaseError))


def is_upstream_error(exc: BaseException) -> bool:
    return isinstance(exc, (httpx.HTTPError, OIDCError))
