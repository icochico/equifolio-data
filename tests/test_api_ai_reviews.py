"""Admin AI-review, valuation-rating and audit-finding endpoints (fake ClickHouse client)."""
from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from src.api import deps  # noqa: E402
from src.api.main import app  # noqa: E402

H = {"X-Admin-Token": "s3cret"}


class _Res:
    def __init__(self, rows):
        self.result_rows = rows


class _FakeCH:
    def __init__(self, rows=()):
        self.rows, self.queries, self.inserts = list(rows), [], []

    def query(self, sql, parameters=None):
        self.queries.append((sql, parameters or {}))
        return _Res(self.rows)

    def insert(self, table, data, column_names=None):
        self.inserts.append((table, data, column_names))


@pytest.fixture
def ch(monkeypatch):
    monkeypatch.setenv("ADMIN_TOKEN", "s3cret")
    fake = _FakeCH()
    # test_api_app installs a module-level override at import; put back whatever was there.
    prev = app.dependency_overrides.get(deps.get_client)
    app.dependency_overrides[deps.get_client] = lambda: fake
    yield fake
    if prev is None:
        app.dependency_overrides.pop(deps.get_client, None)
    else:
        app.dependency_overrides[deps.get_client] = prev


def _review(**kw):
    r = {"review_id": "r1", "symbol": " msft ", "model": "claude-opus-5-5", "status": "done",
         "started_at": "2026-10-24T10:00:00Z", "finished_at": "2026-10-24T10:05:00Z",
         "price_at_review": 410.0, "used_restricted_inputs": True, "result": {"a": 1},
         "usage": {"in": 5}, "cost_usd": 1.5, "step_timings": {"fetch": 2.0}, "error": ""}
    r.update(kw)
    return r


def test_review_routes_require_admin(ch):
    c = TestClient(app)
    bad = {"X-Admin-Token": "nope"}
    for hdr in ({}, bad):
        assert c.put("/v1/admin/ai-reviews", json=_review(), headers=hdr).status_code == 401
        assert c.get("/v1/admin/ai-reviews/MSFT", headers=hdr).status_code == 401
        assert c.get("/v1/admin/ai-reviews/timings?model=m", headers=hdr).status_code == 401
        empty = {"rows": []}
        assert c.put("/v1/admin/ratings/valuation", json=empty, headers=hdr).status_code == 401
        assert c.post("/v1/admin/audit-findings", json=empty, headers=hdr).status_code == 401
    assert ch.inserts == []


def test_put_review_strips_symbol_and_stores_json_strings(ch):
    r = TestClient(app).put("/v1/admin/ai-reviews", json=_review(), headers=H)
    assert r.json() == {"ok": True}
    table, data, cols = ch.inserts[0]
    row = dict(zip(cols, data[0], strict=True))
    assert table == "ai_reviews" and row["symbol"] == "MSFT"
    assert row["result"] == '{"a": 1}' and row["used_restricted_inputs"] == 1
    assert row["updated_at"].tzinfo is not None
    assert abs((datetime.now(UTC) - row["updated_at"]).total_seconds()) < 60


def test_put_review_rejects_bad_status(ch):
    r = TestClient(app).put("/v1/admin/ai-reviews", json=_review(status="weird"), headers=H)
    assert r.status_code == 422


def test_get_review_parses_json_and_passes_filters(ch):
    t = datetime(2026, 10, 24, 10, 0, tzinfo=UTC)
    ch.rows = [("r1", "MSFT", "m", "done", t, None, None, 0, '{"a":1}', '{"u":2}', None,
                '{"s":3}', "")]
    body = TestClient(app).get("/v1/admin/ai-reviews/msft?limit=2&status=done", headers=H).json()
    it = body["items"][0]
    assert it["result"] == {"a": 1} and it["usage"] == {"u": 2} and it["step_timings"] == {"s": 3}
    assert it["finished_at"] is None and it["used_restricted_inputs"] is False
    assert it["started_at"] == "2026-10-24T10:00:00.000Z"
    sql, params = ch.queries[0]
    assert params == {"symbol": "MSFT", "limit": 2, "status": "done"} and "status =" in sql


def test_timings_route_is_not_shadowed_by_symbol(ch):
    ch.rows = [('{"fetch": 1.5}',)]
    body = TestClient(app).get("/v1/admin/ai-reviews/timings?model=m&limit=5", headers=H).json()
    assert body == {"items": [{"step_timings": {"fetch": 1.5}}]}
    assert ch.queries[0][1] == {"model": "m", "limit": 5}


def test_valuation_rows_land_in_ratings(ch):
    rows = [{"symbol": " aapl", "as_of": "2026-10-24", "score": None, "model_version": 2,
             "not_rated_reason": "no fair value", "factors": [{"key": "x"}]}]
    r = TestClient(app).put("/v1/admin/ratings/valuation", json={"rows": rows}, headers=H)
    assert r.json() == {"written": 1}
    table, data, cols = ch.inserts[0]
    row = dict(zip(cols, data[0], strict=True))
    assert table == "ratings" and row["rating"] == "valuation" and row["symbol"] == "AAPL"
    assert row["prediction"] is None and row["score"] is None
    assert row["as_of"] == date(2026, 10, 24) and row["factors"] == '[{"key": "x"}]'


def test_audit_finding_check_id(ch):
    rows = [{"field": "revenue", "symbol": "msft", "period_end": "2026-06-30", "detail": "d"}]
    r = TestClient(app).post("/v1/admin/audit-findings", json={"rows": rows}, headers=H)
    assert r.json() == {"written": 1}
    table, data, cols = ch.inserts[0]
    row = dict(zip(cols, data[0], strict=True))
    assert table == "audit_findings" and row["check_id"] == "ai_review"
    assert row["run_date"] == datetime.now(UTC).date() and row["symbol"] == "MSFT"


def test_empty_rows_write_nothing(ch):
    c = TestClient(app)
    empty = {"rows": []}
    assert c.put("/v1/admin/ratings/valuation", json=empty, headers=H).json() == {"written": 0}
    assert c.post("/v1/admin/audit-findings", json=empty, headers=H).json() == {"written": 0}
    assert ch.inserts == []


def test_put_fair_values_uppercases_and_strips_symbol(ch):
    row = {"symbol": " msft ", "source": "model", "payload": "{}", "reliable": True,
           "model_version": 1, "computed_at": "2026-10-24T10:00:00Z"}
    TestClient(app).put("/v1/admin/fair-values", json={"rows": [row]}, headers=H)
    assert ch.inserts[0][1][0][0] == "MSFT"
