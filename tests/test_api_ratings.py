"""GET /v1/ratings: the Overview ratings, with the price-derived ones internal-only."""
from __future__ import annotations

from datetime import date

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from src.api import auth, deps, keys, licensing  # noqa: E402
from src.api.main import app  # noqa: E402

GROWTH_FACTORS = ('[{"key":"rev_growth_ttm","label":"TTM revenue growth","unit":"frac","value":0.4,'
                  '"pct":null,"period_end":"2026-06-30","impact":0.2,"imputed":false}]')
ROWS = [("growth", date(2026, 10, 12), 72.0, 0.14, 1, "", GROWTH_FACTORS),
        ("health", date(2026, 10, 12), 81.0, 0.02, 1, "", '[{"key":"sigma_1y","impact":-0.1}]'),
        ("valuation_inputs", date(2026, 10, 12), None, None, 1, "", '[{"key":"ps_yield","pct":0.9}]')]


class _Res:
    def __init__(self, rows):
        self.result_rows = rows


class _FakeCH:
    def __init__(self, rows):
        self.rows, self.calls = rows, []

    def query(self, sql, parameters=None):
        self.calls.append((sql, parameters or {}))
        return _Res(self.rows)


@pytest.fixture
def ch():
    fake = _FakeCH(ROWS)
    app.dependency_overrides[deps.get_client] = lambda: fake
    yield fake
    app.dependency_overrides.pop(deps.get_client, None)


def _key(plan: str) -> dict:
    key, h = auth.mint_key()
    keys.store(h, plan, f"{plan}@example.com")
    return {"X-API-Key": key}


def test_ratings_serves_the_latest_row_per_rating(ch):
    r = TestClient(app).get("/v1/ratings/viav", headers=_key("internal"))
    assert r.status_code == 200
    body = r.json()
    assert body["symbol"] == "VIAV" and ch.calls[0][1]["s"] == "VIAV"
    assert body["ratings"]["growth"]["score"] == 72.0
    assert body["ratings"]["growth"]["factors"][0]["key"] == "rev_growth_ttm"
    assert body["ratings"]["health"]["score"] == 81.0


def test_price_derived_ratings_are_withheld_from_customer_plans(ch):
    rs = TestClient(app).get("/v1/ratings/VIAV", headers=_key("pro")).json()["ratings"]
    for name in ("health", "valuation_inputs"):
        assert rs[name]["score"] is None and rs[name]["factors"] == []
        assert "not available on this plan" in rs[name]["not_rated_reason"]
    assert rs["growth"]["score"] == 72.0, "filings-only ratings stay on every plan"


def test_ratings_market_is_not_redistributable():
    assert not licensing.dataset_is_redistributable("ratings_market")


def test_the_inventory_reports_the_ratings_table_under_its_dataset_licence():
    from src.api import inventory
    assert inventory._licence_for("ratings") == licensing.NON_REDISTRIBUTABLE["ratings_market"]
