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
        if "argMaxIf" in sql:                          # /screen (symbol, c0, c1)
            return _FakeResult([("AAA", 25.0, 12.0), ("BBB", 18.0, 9.0)])
        if "GROUP BY symbol, metric" in sql:           # /compare (symbol, metric, value)
            return _FakeResult([("AAA", "roe", 40.0, "2026-06-30", "ttm"),
                                ("AAA", "pe_ratio", 12.0, "2026-06-30", "quarterly"),
                                ("BBB", "roe", 31.0, "2025-12-31", "annual")])
        if "GROUP BY symbol HAVING" in sql:            # /rank (symbol, value)
            return _FakeResult([("AAA", 40.0), ("BBB", 31.0)])
        return _FakeResult([("2024-12-31", 0.32, "quarterly")])  # /metrics


client = TestClient(app)


@pytest.fixture(autouse=True)
def _fake_clickhouse():
    """Set per test: another file's cleanup would remove one set at import."""
    app.dependency_overrides[deps.get_client] = lambda: _FakeClient()
    yield
    app.dependency_overrides.pop(deps.get_client, None)


def _key() -> dict:
    key, h = auth.mint_key()
    keys.store(h, "pro", "you@example.com")
    return {"X-API-Key": key}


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


def test_catalog_lists_known_metrics() -> None:
    r = client.get("/v1/catalog", headers=_key())
    assert r.status_code == 200
    d = r.json()
    assert d["count"] > 100
    assert any(m["id"] == "roe" for m in d["metrics"])


def test_rank_returns_ordered_results() -> None:
    r = client.get("/v1/rank", params={"metric": "roe", "limit": 2}, headers=_key())
    assert r.status_code == 200
    d = r.json()
    assert d["metric"] == "roe" and d["order"] == "desc"
    assert d["results"][0] == {"rank": 1, "symbol": "AAA", "value": 40.0}


def test_rank_rejects_unknown_metric() -> None:
    r = client.get("/v1/rank", params={"metric": "bogus"}, headers=_key())
    assert r.status_code == 400


def test_rank_paginates_with_offset() -> None:
    r = client.get("/v1/rank", params={"metric": "roe", "limit": 2, "offset": 10},
                   headers=_key())
    d = r.json()
    assert d["offset"] == 10 and d["limit"] == 2
    assert d["results"][0]["rank"] == 11    # rank continues from the offset


def test_compare_builds_symbol_metric_matrix() -> None:
    r = client.get("/v1/compare",
                   params={"symbols": "AAA,BBB", "metrics": "roe,pe_ratio"}, headers=_key())
    assert r.status_code == 200
    d = r.json()
    assert d["symbols"] == ["AAA", "BBB"] and d["metrics"] == ["roe", "pe_ratio"]
    aaa = next(row for row in d["data"] if row["symbol"] == "AAA")
    assert aaa == {"symbol": "AAA", "roe": 40.0, "pe_ratio": 12.0}
    bbb = next(row for row in d["data"] if row["symbol"] == "BBB")
    assert bbb["pe_ratio"] is None          # missing metric -> null cell
    # Each value's period and grid, so a reader can tell a trailing year from
    # a filed year, and a current figure from one six quarters old.
    assert d["as_of"] == {"AAA": {"roe": {"dt": "2026-06-30", "period_type": "ttm"},
                                  "pe_ratio": {"dt": "2026-06-30", "period_type": "quarterly"}},
                          "BBB": {"roe": {"dt": "2025-12-31", "period_type": "annual"}}}


def test_compare_rejects_unknown_metric_and_empty() -> None:
    assert client.get("/v1/compare", params={"symbols": "AAA", "metrics": "bogus"},
                      headers=_key()).status_code == 400
    assert client.get("/v1/compare", params={"symbols": "", "metrics": "roe"},
                      headers=_key()).status_code == 400


def test_screen_maps_pivot_columns_back_to_metric_names() -> None:
    r = client.get("/v1/screen",
                   params={"filter": ["roe:gte:15", "pe_ratio:lte:20"], "order_by": "roe"},
                   headers=_key())
    assert r.status_code == 200
    d = r.json()
    assert d["count"] == 2
    assert d["results"][0] == {"symbol": "AAA", "roe": 25.0, "pe_ratio": 12.0}


def test_screen_requires_a_filter() -> None:
    assert client.get("/v1/screen", headers=_key()).status_code == 400


def test_screen_rejects_bad_filter_syntax() -> None:
    r = client.get("/v1/screen", params={"filter": "roe:between:10"}, headers=_key())
    assert r.status_code == 400


def test_rate_limit_headers_and_429(monkeypatch) -> None:
    # a fresh key on a tiny 2/day plan
    monkeypatch.setattr(auth, "plan_for", lambda name: auth.Plan("tiny", 2, None))
    hdr = _key()

    r1 = client.get("/v1/usage", headers=hdr)
    assert r1.status_code == 200 and r1.headers["X-RateLimit-Limit"] == "2"
    assert r1.headers["X-RateLimit-Remaining"] == "1"

    client.get("/v1/usage", headers=hdr)                 # 2nd request (allowed)
    r3 = client.get("/v1/usage", headers=hdr)            # 3rd -> over limit
    assert r3.status_code == 429
    assert r3.headers["X-RateLimit-Remaining"] == "0"


def test_usage_reports_used_and_remaining() -> None:
    hdr = _key()
    client.get("/v1/catalog", headers=hdr)               # 1 request
    d = client.get("/v1/usage", headers=hdr).json()      # 2nd request
    assert d["used_today"] == 2 and d["remaining"] == d["daily_requests"] - 2
