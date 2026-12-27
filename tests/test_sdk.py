"""SDK integration: the client talks to the REAL FastAPI app in-process (httpx
ASGITransport), exercising the typed routes end-to-end. Also checks the OpenAPI
schema carries the response models."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
import httpx  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sdk"))
from findata import FindataClient, FindataError  # noqa: E402

from src.api import auth, deps, keys  # noqa: E402
from src.api.main import app  # noqa: E402



class _InProcess(httpx.BaseTransport):
    """A sync transport that runs the real ASGI app in-process, whichever of
    httpx and httpx2 Starlette's TestClient is built on."""

    def handle_request(self, request):
        r = TestClient(app).request(request.method, str(request.url), headers=dict(request.headers), content=request.read())
        return httpx.Response(r.status_code, headers=dict(r.headers), content=r.content)


_SYNC_TRANSPORT = _InProcess()


class _Res:
    def __init__(self, rows):
        self.result_rows = rows


class _FakeCH:
    def query(self, sql, parameters=None):
        if "argMaxIf" in sql:
            return _Res([("AAA", 25.0, 12.0)])
        if "GROUP BY symbol, metric" in sql:
            return _Res([("AAA", "roe", 40.0, "2025-12-31", "quarterly"),
                         ("AAA", "net_margin", 25.0, "2025-12-31", "ttm")])
        if "GROUP BY symbol HAVING" in sql:  # /rank
            return _Res([("AAA", 40.0), ("BBB", 31.0)])
        return _Res([("2025-12-31", 26.6, "quarterly")])


def _client() -> FindataClient:
    key, h = auth.mint_key()
    keys.store(h, "pro", "sdk@example.com")
    app.dependency_overrides[deps.get_client] = lambda: _FakeCH()
    return FindataClient("http://testserver", api_key=key, transport=_SYNC_TRANSPORT)


def teardown_function():
    app.dependency_overrides.pop(deps.get_client, None)


def test_sdk_rank_and_catalog_against_real_app():
    with _client() as fd:
        cat = fd.catalog()
        assert cat["count"] > 100 and any(m["id"] == "roe" for m in cat["metrics"])

        r = fd.rank("roe", limit=2)
        assert r["metric"] == "roe" and r["results"][0]["symbol"] == "AAA"
        assert r["results"][0]["rank"] == 1


def test_sdk_compare_and_metric_series():
    with _client() as fd:
        c = fd.compare(["AAA"], ["roe", "net_margin"])
        row = c["data"][0]
        assert row["symbol"] == "AAA" and row["roe"] == 40.0 and row["net_margin"] == 25.0

        s = fd.metric("AAA", "net_margin")
        assert s["symbol"] == "AAA" and s["points"][0]["value"] == 26.6


def test_sdk_raises_typed_error_on_bad_request():
    with _client() as fd:
        with pytest.raises(FindataError) as ei:
            fd.rank("not_a_metric")
        assert ei.value.status == 400 and "unknown metric" in ei.value.detail


def test_sdk_missing_key_is_401():
    app.dependency_overrides[deps.get_client] = lambda: _FakeCH()
    try:
        fd = FindataClient("http://testserver", api_key="ak_bogus",
                           transport=_SYNC_TRANSPORT)
        with pytest.raises(FindataError) as ei:
            fd.usage()
        assert ei.value.status == 401
    finally:
        app.dependency_overrides.pop(deps.get_client, None)


def test_openapi_schema_exposes_response_models():
    schema = app.openapi()
    assert "RankResponse" in schema["components"]["schemas"]
    assert "CompareResponse" in schema["components"]["schemas"]
    # the rank route documents its typed 200
    ref = schema["paths"]["/v1/rank"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
    assert ref.endswith("/RankResponse")
