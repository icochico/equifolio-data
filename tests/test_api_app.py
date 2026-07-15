"""FastAPI app integration: auth gate + a data route (fake ClickHouse client)."""
from __future__ import annotations

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from src.api import auth, deps, keys  # noqa: E402
from src.api.main import app  # noqa: E402


class _FakeResult:
    def __init__(self, rows):
        self.result_rows = rows


class _FakeClient:
    def query(self, sql, parameters=None):
        return _FakeResult([("2024-12-31", 0.32)])


app.dependency_overrides[deps.get_client] = lambda: _FakeClient()
client = TestClient(app)


def test_health_open() -> None:
    assert client.get("/health").json() == {"status": "ok"}


def test_metrics_requires_key() -> None:
    r = client.get("/v1/metrics/AAPL", params={"metric": "roic"})
    assert r.status_code == 401


def test_metrics_with_valid_key() -> None:
    key, h = auth.mint_key()
    keys.store(h, "pro", "you@example.com")
    r = client.get("/v1/metrics/AAPL", params={"metric": "roic"},
                   headers={"X-API-Key": key})
    assert r.status_code == 200
    d = r.json()
    assert d["symbol"] == "AAPL" and d["metric"] == "roic"
    assert d["points"][0]["value"] == 0.32


def test_usage_reports_plan() -> None:
    key, h = auth.mint_key()
    keys.store(h, "pro", "you@example.com")
    r = client.get("/v1/usage", headers={"X-API-Key": key})
    assert r.json()["plan"] == "pro" and r.json()["daily_requests"] == 10_000
