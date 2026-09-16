"""Data-quality checks: range bands + staleness + report/endpoint."""
from __future__ import annotations

from datetime import date

import pytest

from src.api import quality


def test_range_findings_flags_out_of_band_only():
    rows = [
        ("AAPL", "net_margin", 26.6),       # ok
        ("GOOGL", "net_margin", 145.0),     # > 100 -> flagged (the YTD-mixup case)
        ("X", "current_ratio", -3.0),       # < 0 -> flagged
        ("Y", "roe", 40.0),                 # ok
        ("Z", "unbanded_metric", 1e9),      # no band -> ignored
        ("W", "net_margin", None),          # null -> ignored
    ]
    f = quality.range_findings(rows)
    flagged = {(x["symbol"], x["metric"]) for x in f}
    assert flagged == {("GOOGL", "net_margin"), ("X", "current_ratio")}
    g = next(x for x in f if x["symbol"] == "GOOGL")
    assert g["kind"] == "out_of_range" and g["value"] == 145.0 and g["band"] == [-200, 100]


def test_staleness_threshold():
    assert quality.staleness_finding("2026-07-01", "2026-07-10", 45) is None   # fresh
    old = quality.staleness_finding("2026-01-01", "2026-07-10", 45)
    assert old["kind"] == "staleness" and old["age_days"] > 45
    assert quality.staleness_finding(None, "2026-07-10")["detail"]              # no data


class _CH:
    def __init__(self, latest, dt):
        self.latest, self.dt = latest, dt

    def query(self, sql):
        import types
        rows = self.latest if "GROUP BY symbol, metric" in sql else [(self.dt,)]
        return types.SimpleNamespace(result_rows=rows)


def test_build_report_aggregates(monkeypatch):
    ch = _CH([("GOOGL", "net_margin", 145.0), ("AAPL", "net_margin", 26.6)], "2026-07-20")
    rep = quality.build_report(ch, today="2026-07-27")
    assert rep["checked"] == 2 and rep["finding_count"] == 1
    assert rep["by_kind"]["out_of_range"] == 1
    assert rep["findings"][0]["symbol"] == "GOOGL"


def test_quality_endpoint_admin_gated(monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from src.api import deps
    from src.api.main import app

    monkeypatch.setenv("ADMIN_TOKEN", "s3cret")
    client = TestClient(app)
    assert client.get("/v1/admin/quality").status_code == 401

    # The route reads the real clock, so the fixture's "latest metric date" has
    # to move with it. Hardcoding one made this test pass until the day it fell
    # past STALE_DAYS, then fail with a staleness finding nobody asked for.
    fresh = date.today().isoformat()
    app.dependency_overrides[deps.get_client] = lambda: _CH([("G", "net_margin", 145.0)], fresh)
    try:
        r = client.get("/v1/admin/quality", headers={"X-Admin-Token": "s3cret"})
    finally:
        app.dependency_overrides.pop(deps.get_client, None)
    assert r.status_code == 200
    body = r.json()
    assert body["finding_count"] == 1
    assert body["findings"][0]["kind"] == "out_of_range", "the implausible margin, not staleness"
