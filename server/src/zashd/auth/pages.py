"""Minimal HTML error pages for login/callback failures and role denials."""

from __future__ import annotations

import html

from fastapi.responses import HTMLResponse

from ..config import AppConfig


def _page(
    *,
    title: str,
    message: str,
    login_url: str,
    status_code: int,
) -> HTMLResponse:
    body = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>{html.escape(title)}</title>
<style>
body {{ font-family: system-ui, -apple-system, "Segoe UI", sans-serif; margin: 0; background: #f5f6f8; color: #1f2328; }}
main {{ max-width: 34rem; margin: 12vh auto; background: #fff; border: 1px solid #d8dee4; border-radius: 10px; padding: 2rem; }}
h1 {{ font-size: 1.25rem; margin: 0 0 .75rem; }}
p {{ line-height: 1.55; margin: .5rem 0; }}
a.button {{ display: inline-block; margin-top: 1rem; padding: .55rem 1rem; border-radius: 6px; background: #2563eb; color: #fff; text-decoration: none; }}
small {{ color: #6b7280; display: block; margin-top: 1.25rem; }}
</style>
</head>
<body>
<main>
<h1>{html.escape(title)}</h1>
<p>{html.escape(message)}</p>
<p><a class="button" href="{html.escape(login_url)}">Sign in again</a></p>
<small>You can close this page after signing in, or return to the dashboard.</small>
</main>
</body>
</html>"""
    return HTMLResponse(
        content=body,
        status_code=status_code,
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'self'",
        },
    )


def login_error_page(config: AppConfig, *, status_code: int = 400, title: str = "Sign-in could not be completed", message: str = "The sign-in request was invalid. Please try again.") -> HTMLResponse:
    login_url = config.server.public_url.rstrip("/") + "/auth/login?prompt=login"
    return _page(title=title, message=message, login_url=login_url, status_code=status_code)


def forbidden_page(config: AppConfig) -> HTMLResponse:
    login_url = config.server.public_url.rstrip("/") + "/auth/login?prompt=login"
    return _page(
        title="Access denied",
        message="Your account is not a member of a group that may access this dashboard.",
        login_url=login_url,
        status_code=403,
    )


def role_conflict_page(config: AppConfig) -> HTMLResponse:
    login_url = config.server.public_url.rstrip("/") + "/auth/login?prompt=login"
    return _page(
        title="Access denied",
        message="Your account is a member of both the writer and reader groups for this dashboard. Ask an administrator to remove one of the memberships, then sign in again.",
        login_url=login_url,
        status_code=403,
    )


def oidc_error_page(config: AppConfig, *, status_code: int = 502, title: str = "Sign-in service unavailable", message: str = "The identity provider could not be reached or returned an invalid response. Please try again.") -> HTMLResponse:
    login_url = config.server.public_url.rstrip("/") + "/auth/login?prompt=login"
    return _page(title=title, message=message, login_url=login_url, status_code=status_code)
