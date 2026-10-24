"""Admin fair-value endpoints: auth, validation and what is written to ClickHouse."""
from __future__ import annotations

from datetime import UTC, datetime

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
    app.dependency_overrides[deps.get_client] = lambda: fake
    yield fake
    app.dependency_overrides.pop(deps.get_client, None)


def _row(symbol="MSFT", **kw):
    r = {"symbol": symbol, "source": "model", "review_id": "", "payload": '{"v":1}',
         "fair_value": 410.5, "upside_pct": 12.5, "verdict": "undervalued", "confidence": "high",
         "reliable": True, "model_version": 3, "vq_score": 80, "vq_fifth": 5,
         "computed_at": "2026-10-24T10:00:00Z"}
    r.update(kw)
    return r


def test_requires_admin_token(ch):
    c = TestClient(app)
    assert c.get("/v1/admin/fair-values?symbols=MSFT").status_code == 401
    bad = {"X-Admin-Token": "nope"}
    assert c.get("/v1/admin/fair-values?symbols=MSFT", headers=bad).status_code == 401
    assert c.put("/v1/admin/fair-values", json={"rows": []}).status_code == 401
    assert c.post("/v1/admin/fair-values/delete", json={"symbols": ["A"]}).status_code == 401
    assert c.get("/v1/admin/fair-values/value-quality?model_version=1").status_code == 401
    assert ch.inserts == [] and ch.queries == []


def test_put_inserts_rows(ch):
    rows = [_row("MSFT"), _row("AAPL", reliable=False, fair_value=None, vq_score=None)]
    r = TestClient(app).put("/v1/admin/fair-values", json={"rows": rows}, headers=H)
    assert r.status_code == 200 and r.json() == {"written": 2}
    assert len(ch.inserts) == 1
    table, data, cols = ch.inserts[0]
    assert table == "fair_values"
    assert cols == ["symbol", "source", "review_id", "payload", "fair_value", "upside_pct",
                    "verdict", "confidence", "reliable", "model_version", "vq_score", "vq_fifth",
                    "deleted", "computed_at"]
    by = [dict(zip(cols, d, strict=True)) for d in data]
    assert [b["symbol"] for b in by] == ["MSFT", "AAPL"]
    assert by[0]["reliable"] == 1 and by[1]["reliable"] == 0
    assert by[0]["deleted"] == 0
    assert by[0]["computed_at"] == datetime(2026, 10, 24, 10, 0, tzinfo=UTC)


def test_put_rejects_bad_source(ch):
    body = {"rows": [_row(source="llm")]}
    r = TestClient(app).put("/v1/admin/fair-values", json=body, headers=H)
    assert r.status_code == 422 and ch.inserts == []


def test_get_caps_symbols(ch):
    c = TestClient(app)
    ok = ",".join(f"S{i}" for i in range(500))
    assert c.get(f"/v1/admin/fair-values?symbols={ok}", headers=H).status_code == 200
    too_many = ",".join(f"S{i}" for i in range(501))
    assert c.get(f"/v1/admin/fair-values?symbols={too_many}", headers=H).status_code == 422


def test_get_serves_rows_as_rfc3339(ch):
    ch.rows = [("MSFT", "model", "", '{"v":1}', 410.5, 12.5, "undervalued", "high", 1, 3, 80, 5,
                datetime(2026, 10, 24, 10, 0, 0, 123000))]
    r = TestClient(app).get("/v1/admin/fair-values?symbols=msft,MSFT&source=model", headers=H)
    assert r.status_code == 200
    item = r.json()["items"][0]
    assert item["computed_at"] == "2026-10-24T10:00:00.123Z" and item["reliable"] is True
    assert ch.queries[0][1] == {"symbols": ["MSFT"], "source": "model"}


def test_delete_writes_tombstones(ch):
    before = datetime.now(UTC)
    r = TestClient(app).post("/v1/admin/fair-values/delete",
                             json={"symbols": ["msft", "AAPL"], "source": "model"}, headers=H)
    assert r.json() == {"deleted": 2}
    table, data, cols = ch.inserts[0]
    by = [dict(zip(cols, d, strict=True)) for d in data]
    assert table == "fair_values" and {b["symbol"] for b in by} == {"MSFT", "AAPL"}
    assert all(b["deleted"] == 1 and b["source"] == "model" for b in by)
    assert all(before <= b["computed_at"] <= datetime.now(UTC) for b in by)


def test_value_quality_passes_filters(ch):
    url = "/v1/admin/fair-values/value-quality?limit=10&max_age_days=3&model_version=3"
    r = TestClient(app).get(url, headers=H)
    assert r.status_code == 200 and r.json() == {"count": 0, "items": []}
    assert ch.queries[0][1] == {"model_version": 3, "max_age_days": 3, "limit": 10}
