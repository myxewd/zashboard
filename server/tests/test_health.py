"""Health/readiness endpoint tests."""

from __future__ import annotations


async def test_healthz_and_readyz(harness):
    r = await harness.client.get("/api/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}
    assert r.headers["cache-control"] == "no-store"
    r = await harness.client.get("/api/readyz")
    assert r.status_code == 200
    assert r.json() == {"status": "ready"}
    assert r.headers["cache-control"] == "no-store"


async def test_readyz_reports_database_failure(harness):
    old_engine = harness.app.state.engine

    class BrokenEngine:
        class Dialect:
            name = "sqlite"

        dialect = Dialect()

        def connect(self):
            raise RuntimeError("db down")

    harness.app.state.engine = BrokenEngine()
    try:
        r = await harness.client.get("/api/readyz")
        assert r.status_code == 503
        assert r.json()["error"]["code"] == "not_ready"
        assert r.headers["cache-control"] == "no-store"
    finally:
        harness.app.state.engine = old_engine
        # Readiness recovers.
        r = await harness.client.get("/api/readyz")
        assert r.status_code == 200
