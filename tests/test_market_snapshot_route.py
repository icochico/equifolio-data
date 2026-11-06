"""GET /v1/market-snapshot: the fair value's resellable price and multiples."""
from __future__ import annotations

from datetime import date

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from src.api import auth, deps, keys  # noqa: E402
from src.api.main import app  # noqa: E402

SNAP = [("IEXCO", date(2026, 10, 13), 50.0, date(2026, 10, 12), "iex", 5e9, 5.5e9,
         20.0, 3.0, 25.0, 12.0, 3.2, 4.0, 0.31, 0.12, "forecast", 10.0,
         110.0, 0.15, "to_common", "bank", 1.6, 1.02),
        ("NOPX", date(2026, 10, 13), None, None, "", None, None, None, None, None,
         None, None, None, None, None, "", 1.0, None, None, "", "", None, None)]
NAV = {"VFIAX": (date.today().replace(day=1), 25.5),
       "OLDFUND": (date(2024, 6, 30), 9.5)}


class _Res:
    def __init__(self, rows):
        self.result_rows = rows


class _FakeCH:
    def query(self, sql, parameters=None):
        if "FROM market_snapshot" in sql:
            return _Res([r for r in SNAP if r[0] in parameters["s"]])
        if "fund_nav" in sql:  # each ticker's newest NAV, in one read
            return _Res([(t, *NAV[t]) for t in parameters["s"] if t in NAV])
        return _Res([])


def _key(plan: str) -> dict:
    key, h = auth.mint_key()
    keys.store(h, plan, f"{plan}@example.com")
    return {"X-API-Key": key}


def _get(qs: str, plan: str = "internal"):
    app.dependency_overrides[deps.get_client] = lambda: _FakeCH()
    try:
        return TestClient(app).get(f"/v1/market-snapshot?{qs}", headers=_key(plan))
    finally:
        app.dependency_overrides.pop(deps.get_client, None)


@pytest.mark.parametrize("plan", ["internal", "free"])
def test_the_route_serves_snapshots_with_attribution(plan):
    r = _get("symbols=iexco,NOPX", plan)
    assert r.status_code == 200
    b = r.json()
    items = {i["symbol"]: i for i in b["items"]}
    assert items["IEXCO"]["price_source"] == "iex" and items["IEXCO"]["volatility_1y"] == 0.31
    assert items["IEXCO"]["price_date"] == "2026-10-12" and items["IEXCO"]["pe"] == 20.0
    assert items["IEXCO"]["split_factor"] == 10.0
    assert items["NOPX"]["price"] is None
    assert "IEX" in b["attribution"]


def test_a_mutual_fund_is_priced_at_its_filed_nav():
    items = {i["symbol"]: i for i in _get("symbols=VFIAX").json()["items"]}
    assert items["VFIAX"]["price"] == 25.5 and items["VFIAX"]["price_source"] == "nport_nav"
    assert items["VFIAX"]["price_date"] == str(date.today().replace(day=1))


def test_a_nav_older_than_120_days_is_no_price():
    assert _get("symbols=OLDFUND").json()["items"] == []


def test_no_iex_price_no_iex_attribution():
    assert _get("symbols=NOPX").json()["attribution"] is None


def test_at_most_fifty_symbols():
    assert _get("symbols=" + ",".join(f"S{i}" for i in range(51))).status_code == 400


def test_the_job_is_scheduled_after_the_iex_load():
    from src import scheduler
    assert scheduler.JOBS["compute:market-snapshot"].hour == 13
    assert scheduler.JOBS["ingest:iex-hist"].hour < 13


def test_the_book_lens_columns_are_served():
    # The text columns must not go through the numeric conversion: a cohort
    # of '' raised and every symbol's snapshot came back a 500.
    items = {i["symbol"]: i for i in _get("symbols=IEXCO,NOPX").json()["items"]}
    assert items["IEXCO"]["book_lens_cohort"] == "bank" and items["IEXCO"]["rote_basis"] == "to_common"
    assert items["IEXCO"]["justified_ptb"] == 1.6 and items["IEXCO"]["tbvps_common"] == 110.0
    assert items["NOPX"]["book_lens_cohort"] == "" and items["NOPX"]["justified_ptb"] is None
