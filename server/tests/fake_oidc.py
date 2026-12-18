"""Offline fake Keycloak-compatible OIDC provider for tests.

Implements discovery, JWKS, authorization-code + PKCE S256 token exchange and
RS256/unsigned ID token issuance. No network beyond 127.0.0.1 is used.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _int_to_b64(value: int) -> str:
    length = (value.bit_length() + 7) // 8
    return b64url(value.to_bytes(length, "big"))


_KEYSET: tuple[Any, Any] | None = None


def _get_keys() -> tuple[Any, Any]:
    global _KEYSET
    if _KEYSET is None:
        _KEYSET = (
            rsa.generate_private_key(public_exponent=65537, key_size=2048),
            rsa.generate_private_key(public_exponent=65537, key_size=2048),
        )
    return _KEYSET


class FakeOIDC:
    def __init__(
        self,
        *,
        client_id: str = "zashboard",
        client_secret: str = "test-secret",
        discovery_advertise: dict[str, Any] | None = None,
    ) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self.realm_path = "/realms/test"
        self._key, self._wrong_key = _get_keys()
        self.kid = "test-key-1"
        self._codes: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        self.discovery_advertise = dict(discovery_advertise or {})
        self.token_error: tuple[int, dict[str, Any]] | None = None
        self.fail_pkce = False
        self.requests: list[tuple[str, str]] = []
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self._server.idp = self  # type: ignore[attr-defined]
        self.port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.issuer = self.base_url + self.realm_path
        self._thread = threading.Thread(target=self._server.serve_forever, name="fake-oidc", daemon=True)
        self._thread.start()

    def _make_handler(self):
        idp = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "FakeKeycloak/1.0"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, status: int, payload: Any) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _send_text(self, status: int, text: str) -> None:
                raw = text.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                idp.requests.append(("GET", parsed.path))
                prefix = idp.realm_path
                if parsed.path == prefix + "/.well-known/openid-configuration":
                    discover = {
                        "issuer": idp.issuer,
                        "authorization_endpoint": idp.base_url + prefix + "/protocol/openid-connect/auth",
                        "token_endpoint": idp.base_url + prefix + "/protocol/openid-connect/token",
                        "jwks_uri": idp.base_url + prefix + "/protocol/openid-connect/certs",
                        "userinfo_endpoint": idp.base_url + prefix + "/protocol/openid-connect/userinfo",
                        "end_session_endpoint": idp.base_url + prefix + "/protocol/openid-connect/logout",
                        "response_types_supported": ["code"],
                        "subject_types_supported": ["public"],
                        "id_token_signing_alg_values_supported": ["RS256", "PS256"],
                        "scopes_supported": ["openid", "profile", "email", "groups"],
                        "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post"],
                        "code_challenge_methods_supported": ["S256"],
                        "claims_supported": ["sub", "name", "preferred_username", "email", "groups"],
                    }
                    discover.update(idp.discovery_advertise)
                    self._send_json(200, discover)
                    return
                if parsed.path == prefix + "/protocol/openid-connect/auth":
                    self._send_text(200, "fake authorize endpoint")
                    return
                if parsed.path == prefix + "/protocol/openid-connect/certs":
                    numbers = idp._key.public_key().public_numbers()
                    self._send_json(
                        200,
                        {
                            "keys": [
                                {
                                    "kty": "RSA",
                                    "kid": idp.kid,
                                    "use": "sig",
                                    "alg": "RS256",
                                    "n": _int_to_b64(numbers.n),
                                    "e": _int_to_b64(numbers.e),
                                }
                            ]
                        },
                    )
                    return
                if parsed.path == prefix + "/protocol/openid-connect/userinfo":
                    # Not used by zashd; return a minimal response if ever queried.
                    self._send_json(401, {"error": "invalid_token"})
                    return
                self._send_text(404, "not found")

            def do_POST(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                idp.requests.append(("POST", parsed.path))
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length).decode("utf-8") if length else ""
                prefix = idp.realm_path
                if parsed.path != prefix + "/protocol/openid-connect/token":
                    self._send_text(404, "not found")
                    return
                if idp.token_error is not None:
                    status, payload = idp.token_error
                    self._send_json(status, payload)
                    return
                form = {k: v[-1] for k, v in parse_qs(body, keep_blank_values=True).items()}
                # Client authentication (basic or post).
                auth_header = self.headers.get("Authorization") or ""
                client_id = form.get("client_id")
                client_secret = form.get("client_secret")
                if auth_header.lower().startswith("basic "):
                    try:
                        decoded = base64.b64decode(auth_header.split(" ", 1)[1]).decode("utf-8")
                        client_id, client_secret = decoded.split(":", 1)
                    except Exception:
                        self._send_json(401, {"error": "invalid_client"})
                        return
                if client_id != idp.client_id or client_secret != idp.client_secret:
                    self._send_json(401, {"error": "invalid_client", "error_description": "bad client"})
                    return
                if form.get("grant_type") != "authorization_code":
                    self._send_json(400, {"error": "unsupported_grant_type"})
                    return
                code = form.get("code", "")
                with idp._lock:
                    record = idp._codes.get(code)
                    if record is None or record.get("used"):
                        self._send_json(400, {"error": "invalid_grant", "error_description": "invalid code"})
                        return
                    record["used"] = True
                redirect_uri = form.get("redirect_uri", "")
                if redirect_uri != record["redirect_uri"]:
                    self._send_json(400, {"error": "invalid_grant", "error_description": "redirect mismatch"})
                    return
                verifier = form.get("code_verifier", "")
                challenge = record.get("code_challenge", "")
                method = record.get("code_challenge_method", "")
                if method != "S256" or not challenge or idp.fail_pkce:
                    self._send_json(400, {"error": "invalid_grant", "error_description": "pkce required"})
                    return
                expected = b64url(hashlib.sha256(verifier.encode("ascii")).digest())
                if not secrets.compare_digest(expected, challenge):
                    self._send_json(400, {"error": "invalid_grant", "error_description": "pkce mismatch"})
                    return
                token = idp._build_token(record)
                self._send_json(
                    200,
                    {
                        "access_token": "fake-access-token-" + secrets.token_urlsafe(8),
                        "token_type": "Bearer",
                        "expires_in": 300,
                        "scope": "openid profile email",
                        "id_token": token,
                    },
                )

        return Handler

    def _build_token(self, record: dict[str, Any]) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "aud": self.client_id,
            "sub": "user-1",
            "name": "Test User",
            "preferred_username": "testuser",
            "email": "test@example.com",
            "iat": now,
            "exp": now + 300,
            "nonce": record["nonce"],
            "azp": self.client_id,
            "groups": record.get("groups", ["/allowed"]),
        }
        claims.update(record.get("claims_override") or {})
        for key in record.get("remove_claims") or []:
            claims.pop(key, None)
        alg = record.get("alg", "RS256")
        header: dict[str, Any] = {"typ": "JWT", "alg": alg}
        if alg != "none":
            header["kid"] = self.kid
        signing_input = b64url(json.dumps(header, separators=(",", ":")).encode("utf-8")) + "." + b64url(
            json.dumps(claims, separators=(",", ":")).encode("utf-8")
        )
        if alg == "none":
            sig = b""
        else:
            key = self._wrong_key if record.get("sign_with_wrong_key") else self._key
            sig = key.sign(signing_input.encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
        return signing_input + "." + b64url(sig)

    def authorize_callback(
        self,
        authorization_url: str,
        *,
        groups: list[str] | None = None,
        claims_override: dict[str, Any] | None = None,
        remove_claims: list[str] | None = None,
        alg: str = "RS256",
        sign_with_wrong_key: bool = False,
    ) -> str:
        """Register an authorization code for the parsed authorize URL and return
        the callback URL (redirect_uri + code + state)."""
        parsed = urlparse(authorization_url)
        query = {k: v[-1] for k, v in parse_qs(parsed.query, keep_blank_values=True).items()}
        record = {
            "state": query.get("state", ""),
            "nonce": query.get("nonce", ""),
            "code_challenge": query.get("code_challenge", ""),
            "code_challenge_method": query.get("code_challenge_method", ""),
            "redirect_uri": query.get("redirect_uri", ""),
            "client_id": query.get("client_id", ""),
            "groups": ["/allowed"] if groups is None else groups,
            "claims_override": claims_override,
            "remove_claims": remove_claims,
            "alg": alg,
            "sign_with_wrong_key": sign_with_wrong_key,
            "used": False,
        }
        code = secrets.token_urlsafe(24)
        with self._lock:
            self._codes[code] = record
        return f"{record['redirect_uri']}?code={quote(code)}&state={quote(record['state'])}"

    def token_for_code(self, code: str) -> dict[str, Any] | None:
        with self._lock:
            return self._codes.get(code)

    def close(self) -> None:
        try:
            self._server.shutdown()
        finally:
            self._server.server_close()
            self._thread.join(timeout=2)
