"""Dashboard stats aggregation + routes."""
from __future__ import annotations

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from src.api import deps, stats  # noqa: E402
from src.api.main import app  # noqa: E402


class _Res:
    def __init__(self, rows):
        self.result_rows = rows


class _FakeCH:
    def query(self, sql, parameters=None):
        if "GROUP BY metric" in sql:                    # top metrics (check first)
            return _Res([("net_margin", 800, 6), ("roe", 600, 6)])
        if "count(DISTINCT metric)" in sql:
            return _Res([(42,)])
        if "count(DISTINCT symbol)" in sql:
            return _Res([(6,)])
        if "max(dt)" in sql:
            return _Res([("2026-06-30",)])
        if "count() FROM metric_values" in sql:
            return _Res([(50000,)])
        if sql.startswith("SELECT count() FROM "):      # per-table counts
            return _Res([(1234,)])
        return _Res([(0,)])


def test_build_stats_shapes_catalog_coverage_tables_jobs(monkeypatch):
    monkeypatch.setattr("src.db.pg.job_status",
                        lambda conn: [{"job": "ingest:edgar", "last_status": "ok",
                                       "last_rows": 2634, "last_finished": "x", "message": None}])
    s = stats.build_stats(_FakeCH(), object())

    assert s["catalog"]["total"] > 100 and s["catalog"]["scores"] == 8
    assert s["coverage"]["metrics_with_data"] == 42 and s["coverage"]["symbols"] == 6
    assert s["coverage"]["metric_values_rows"] == 50000
    assert 0 < s["coverage"]["pct"] <= 100
    assert s["tables"]["eod_bars"] == 1234                # per-table count
    assert s["top_metrics"][0] == {"metric": "net_margin", "rows": 800, "symbols": 6}
    assert s["jobs"][0]["job"] == "ingest:edgar"


def test_dashboard_page_served():
    r = TestClient(app).get("/dashboard")
    assert r.status_code == 200 and "findata" in r.text
    assert "text/html" in r.headers["content-type"]


def test_stats_endpoint_requires_admin(monkeypatch):
    monkeypatch.setenv("ADMIN_TOKEN", "s3cret")
    client = TestClient(app)
    assert client.get("/v1/admin/stats").status_code == 401   # no token

    monkeypatch.setattr("src.db.pg.job_status", lambda conn: [])
    app.dependency_overrides[deps.get_client] = lambda: _FakeCH()
    app.dependency_overrides[deps.get_pg] = lambda: object()
    try:
        r = client.get("/v1/admin/stats", headers={"X-Admin-Token": "s3cret"})
    finally:
        app.dependency_overrides.pop(deps.get_client, None)
        app.dependency_overrides.pop(deps.get_pg, None)
    assert r.status_code == 200 and r.json()["coverage"]["metrics_with_data"] == 42
