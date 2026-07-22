"""Admin key-management API: token gate + create/list/revoke lifecycle."""
from __future__ import annotations

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from src.api import deps  # noqa: E402
from src.api.main import app  # noqa: E402

client = TestClient(app)
ADMIN = {"X-Admin-Token": "s3cret"}


def test_admin_disabled_without_env(monkeypatch):
    monkeypatch.delenv("ADMIN_TOKEN", raising=False)
    assert client.post("/v1/admin/keys", json={"email": "a@x.com"}).status_code == 503


def test_admin_rejects_bad_token(monkeypatch):
    monkeypatch.setenv("ADMIN_TOKEN", "s3cret")
    r = client.post("/v1/admin/keys", json={"email": "a@x.com"},
                    headers={"X-Admin-Token": "wrong"})
    assert r.status_code == 401


def test_create_list_revoke_lifecycle(monkeypatch):
    monkeypatch.setenv("ADMIN_TOKEN", "s3cret")

    created = client.post("/v1/admin/keys", json={"email": "dev@x.com", "plan": "pro"},
                          headers=ADMIN).json()
    assert created["key"].startswith("ak_") and created["plan"] == "pro"
    kh = created["key_hash"]

    # the new key works against a data route
    assert client.get("/v1/usage", headers={"X-API-Key": created["key"]}).status_code == 200

    listed = client.get("/v1/admin/keys", params={"email": "dev@x.com"}, headers=ADMIN).json()
    assert any(k["key_hash"] == kh for k in listed["keys"])

    assert client.post("/v1/admin/keys/revoke", json={"key_hash": kh},
                       headers=ADMIN).status_code == 200
    # revoked key no longer authenticates
    assert client.get("/v1/usage", headers={"X-API-Key": created["key"]}).status_code == 401


def test_create_key_rejects_unknown_plan(monkeypatch):
    monkeypatch.setenv("ADMIN_TOKEN", "s3cret")
    r = client.post("/v1/admin/keys", json={"email": "a@x.com", "plan": "enterprise"},
                    headers=ADMIN)
    assert r.status_code == 400


def test_jobs_status_reports_freshness(monkeypatch):
    from datetime import UTC, datetime, timedelta
    monkeypatch.setenv("ADMIN_TOKEN", "s3cret")
    monkeypatch.setattr("src.db.pg.job_status", lambda conn: [
        {"job": "ingest:edgar", "last_status": "ok", "last_rows": 2634,
         "last_finished": "2026-07-22 03:05", "message": None}])
    monkeypatch.setattr("src.db.pg.last_success_map",
                        lambda conn: {"ingest:edgar": datetime.now(UTC) - timedelta(hours=6)})
    app.dependency_overrides[deps.get_pg] = lambda: object()
    try:
        d = client.get("/v1/admin/jobs", headers=ADMIN).json()
    finally:
        app.dependency_overrides.pop(deps.get_pg, None)
    job = d["jobs"][0]
    assert job["job"] == "ingest:edgar" and job["last_status"] == "ok"
    assert 5.5 < job["hours_since_success"] < 6.5


def test_jobs_endpoints_require_admin_token(monkeypatch):
    monkeypatch.delenv("ADMIN_TOKEN", raising=False)
    assert client.get("/v1/admin/jobs").status_code == 503
