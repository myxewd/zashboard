"""Alembic migration smoke test on SQLite (PostgreSQL cannot run in this env)."""

from __future__ import annotations

import sqlite3

import yaml

from zashd.migrate import run_migrations


def test_migrate_sqlite_creates_schema_and_is_idempotent(tmp_path):
    db_path = (tmp_path / "migrated.db").as_posix()
    cfg = {
        "devmode": False,
        "server": {
            "listen": "127.0.0.1:8787",
            "public-url": "https://example.test/api",
            "allowed-origins": ["https://example.test"],
            "cookie-path": "/api",
        },
        "database": {"url": f"sqlite+aiosqlite:///{db_path}"},
        "session": {"cookie-name": "__Secure-zashd_session", "cookie-secure": True},
        "auth": {
            "oidc": {
                "issuer": "https://idp.example.test/realms/test",
                "client-id": "zashboard",
                "client-secret": "test-secret",
                "allowed-grp": ["/allowed"],
                "readonly-grp": [],
                "redirect-url": "https://example.test/api/auth/callback",
            }
        },
        "image-proxy": {"cache-dir": None},
    }
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    assert run_migrations(str(cfg_path)) == 0
    # Running migrations again must be a no-op.
    assert run_migrations(str(cfg_path)) == 0
    conn = sqlite3.connect(db_path)
    try:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"zashd_config", "zashd_sessions", "alembic_version"} <= tables
        rows = list(conn.execute("SELECT id, revision, schema_version, settings, backends, active_uuid FROM zashd_config"))
        assert len(rows) == 1
        assert rows[0][0] == 1
        assert rows[0][1] == 0
        assert rows[0][2] == 1
        assert rows[0][3] == "{}"
        assert rows[0][4] == "[]"
        assert rows[0][5] == ""
        version = list(conn.execute("SELECT version_num FROM alembic_version"))
        assert version == [("0001_initial",)]
        indexes = {row[1] for row in conn.execute("PRAGMA index_list('zashd_sessions')")}
        assert "zashd_sessions_expiry_idx" in indexes
    finally:
        conn.close()
