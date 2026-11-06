"""/market-snapshot prices its unpriced funds in one query."""
from __future__ import annotations

from datetime import date, timedelta

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from src.api import auth, deps, keys  # noqa: E402
from src.api.main import app  # noqa: E402


class _CH:
    def __init__(self):
        self.sql: list[str] = []

    def query(self, sql, parameters=None):
        self.sql.append(sql)
        rows = []
        if "FROM fund_nav" in sql:
            rows = [("VFIAX", date.today() - timedelta(days=3), 512.5),
                    ("OLDFX", date.today() - timedelta(days=400), 10.0)]
        return type("R", (), {"result_rows": rows})()


def test_funds_without_a_close_get_their_nav_in_one_query():
    """One query per unpriced symbol, each over fund_filings FINAL, made a
    50-symbol request 50 round trips."""
    fake = _CH()
    app.dependency_overrides[deps.get_client] = lambda: fake
    try:
        key, h = auth.mint_key()
        keys.store(h, "pro", "pro@example.com")
        r = TestClient(app).get("/v1/market-snapshot", params={"symbols": "VFIAX,OLDFX,NONE"},
                                headers={"X-API-Key": key})
    finally:
        app.dependency_overrides.pop(deps.get_client, None)
    assert r.status_code == 200
    assert sum("FROM fund_nav" in s for s in fake.sql) == 1
    items = {i["symbol"]: i for i in r.json()["items"]}
    assert items["VFIAX"]["price"] == 512.5 and items["VFIAX"]["price_source"] == "nport_nav"
    assert "OLDFX" not in items, "a NAV older than a mark's bound is no current price"
