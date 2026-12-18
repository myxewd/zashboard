"""Opaque DB-backed sessions, CSRF tokens, cookie handling and role computation."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from fastapi import Request
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..config import AppConfig, OIDCConfig
from ..db import ensure_utc, utcnow
from ..errors import ApiError
from ..models import SessionRow

CSRF_HEADER = "X-Zashd-CSRF"


def hash_token(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


def derive_csrf_token(session_token: str) -> str:
    """Derive the session-bound CSRF token from the opaque session token.

    Only the hash of this value is stored (zashd_sessions.csrf_hash); the raw
    value is returned by GET /auth/session to the holder of the session cookie.
    """
    digest = hmac.new(session_token.encode("utf-8"), b"zashd-csrf-v1", hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def csrf_hash_for(csrf_token: str) -> bytes:
    return hashlib.sha256(csrf_token.encode("utf-8")).digest()


def compute_role(groups: list[str], oidc: OIDCConfig) -> str:
    """Return writer/reader/conflict/none based on exact direct group claims."""
    allowed = set(oidc.allowed_grp)
    readonly = set(oidc.readonly_grp)
    claim = {g.strip() for g in groups if isinstance(g, str) and g.strip()}
    is_writer = bool(claim & allowed)
    is_reader = bool(claim & readonly)
    if is_writer and is_reader:
        return "conflict"
    if is_writer:
        return "writer"
    if is_reader:
        return "reader"
    return "none"


@dataclass
class SessionContext:
    token: str
    token_hash: bytes
    csrf_token: str
    subject: str
    username: str | None = None
    display_name: str | None = None
    email: str | None = None
    groups: list[str] = field(default_factory=list)
    role: str | None = None
    expires_at: datetime | None = None
    absolute_expires: datetime | None = None

    @property
    def actor_name(self) -> str | None:
        return self.display_name or self.username or self.email or self.subject

    def user_payload(self) -> dict:
        return {
            "sub": self.subject,
            "name": self.display_name or "",
            "username": self.username or "",
            "email": self.email or "",
            "groups": list(self.groups),
        }


def set_session_cookie(response, token: str, config: AppConfig) -> None:
    response.set_cookie(
        key=config.session.cookie_name,
        value=token,
        max_age=config.session.ttl_seconds,
        path=config.server.cookie_path,
        secure=config.session.cookie_secure,
        httponly=True,
        samesite=config.session.cookie_same_site,
    )


def clear_session_cookie(response, config: AppConfig) -> None:
    response.delete_cookie(
        key=config.session.cookie_name,
        path=config.server.cookie_path,
        secure=config.session.cookie_secure,
        httponly=True,
        samesite=config.session.cookie_same_site,
    )


class SessionManager:
    def __init__(self, config: AppConfig, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self.config = config
        self.session_factory = session_factory

    def _row_to_context(self, token: str, row: SessionRow) -> SessionContext:
        csrf_token = derive_csrf_token(token)
        return SessionContext(
            token=token,
            token_hash=hash_token(token),
            csrf_token=csrf_token,
            subject=row.subject,
            username=row.username,
            display_name=row.display_name,
            email=row.email,
            groups=list(row.groups or []),
            expires_at=ensure_utc(row.expires_at),
            absolute_expires=ensure_utc(row.absolute_expires),
        )

    async def create_session(
        self,
        *,
        subject: str,
        username: str | None,
        display_name: str | None,
        email: str | None,
        groups: list[str],
    ) -> SessionContext:
        token = secrets.token_urlsafe(32)
        csrf_token = derive_csrf_token(token)
        now = utcnow()
        ttl = timedelta(seconds=self.config.session.ttl_seconds)
        idle = timedelta(seconds=self.config.session.idle_seconds)
        absolute = now + ttl
        expires = min(now + idle, absolute)
        row = SessionRow(
            token_hash=hash_token(token),
            subject=subject,
            username=username,
            display_name=display_name,
            email=email,
            groups=list(groups),
            csrf_hash=csrf_hash_for(csrf_token),
            created_at=now,
            last_seen_at=now,
            expires_at=expires,
            absolute_expires=absolute,
            revoked_at=None,
        )
        async with self.session_factory() as session:
            async with session.begin():
                session.add(row)
        return SessionContext(
            token=token,
            token_hash=row.token_hash,
            csrf_token=csrf_token,
            subject=subject,
            username=username,
            display_name=display_name,
            email=email,
            groups=list(groups),
            expires_at=expires,
            absolute_expires=absolute,
        )

    async def get_optional(self, request: Request) -> SessionContext | None:
        token = request.cookies.get(self.config.session.cookie_name)
        if not token:
            return None
        token_hash = hash_token(token)
        now = utcnow()
        async with self.session_factory() as session:
            async with session.begin():
                row = await session.get(SessionRow, token_hash)
                if row is None or row.revoked_at is not None:
                    return None
                expires = ensure_utc(row.expires_at)
                absolute = ensure_utc(row.absolute_expires)
                if expires is None or absolute is None or expires <= now or absolute <= now:
                    return None
                # Sliding idle expiry, capped by the absolute expiry.
                new_exp = min(now + timedelta(seconds=self.config.session.idle_seconds), absolute)
                row.last_seen_at = now
                row.expires_at = new_exp
                ctx = self._row_to_context(token, row)
                ctx.expires_at = new_exp
                return ctx

    async def require(self, request: Request) -> SessionContext:
        ctx = await self.get_optional(request)
        if ctx is None:
            had_cookie = self.config.session.cookie_name in request.cookies
            raise ApiError(
                401,
                "unauthenticated",
                "Authentication required",
                clear_session_cookie=had_cookie,
            )
        return ctx

    async def enforce_role(self, ctx: SessionContext) -> SessionContext:
        role = compute_role(ctx.groups, self.config.auth.oidc)
        if role == "conflict":
            await self.revoke_token_hash(ctx.token_hash)
            raise ApiError(
                403,
                "role_conflict",
                "Your account belongs to both the writer and reader groups; access has been revoked.",
                clear_session_cookie=True,
            )
        if role == "none":
            await self.revoke_token_hash(ctx.token_hash)
            raise ApiError(
                403,
                "forbidden",
                "Your account is not a member of an authorised group.",
                clear_session_cookie=True,
            )
        ctx.role = role
        return ctx

    async def require_authenticated(self, request: Request) -> SessionContext:
        ctx = await self.require(request)
        return await self.enforce_role(ctx)

    async def revoke_token_hash(self, token_hash: bytes) -> None:
        now = utcnow()
        async with self.session_factory() as session:
            async with session.begin():
                await session.execute(
                    update(SessionRow)
                    .where(SessionRow.token_hash == token_hash, SessionRow.revoked_at.is_(None))
                    .values(revoked_at=now)
                )

    async def revoke_request_session(self, request: Request) -> None:
        token = request.cookies.get(self.config.session.cookie_name)
        if token:
            await self.revoke_token_hash(hash_token(token))

    async def revoke_subject_sessions(self, subject: str) -> None:
        now = utcnow()
        async with self.session_factory() as session:
            async with session.begin():
                await session.execute(
                    update(SessionRow)
                    .where(SessionRow.subject == subject, SessionRow.revoked_at.is_(None))
                    .values(revoked_at=now)
                )

    @staticmethod
    def verify_csrf(request: Request, ctx: SessionContext) -> None:
        header = request.headers.get(CSRF_HEADER)
        if not header:
            raise ApiError(403, "csrf_failed", f"Missing {CSRF_HEADER} header")
        if not hmac.compare_digest(header, ctx.csrf_token):
            raise ApiError(403, "csrf_failed", "Invalid CSRF token")

    def session_payload(self, ctx: SessionContext) -> dict:
        assert ctx.role in ("writer", "reader")
        writer = ctx.role == "writer"
        return {
            "user": ctx.user_payload(),
            "role": ctx.role,
            "csrfToken": ctx.csrf_token,
            "devmode": self.config.devmode,
            "capabilities": {
                "writeConfig": writer and self.config.devmode,
                "writeMihomo": writer,
            },
        }


def session_manager_from_app(request: Request) -> SessionManager:
    return request.app.state.sessions
