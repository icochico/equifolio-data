"""GET /v1/earnings-reactions: the moves after a company's latest reports."""
from __future__ import annotations

from datetime import date, timedelta

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from src.api import auth, deps, keys  # noqa: E402
from src.api.main import app  # noqa: E402


def _weekdays(start: date, n: int) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


CAL = _weekdays(date(2026, 6, 1), 80)
AUG = date(2026, 8, 12)   # amc: base 12 Aug at 95, then +10%
MAY = date(2026, 6, 10)   # bmo: base 9 Jun at 100, then -5%
RELEASES = [(date(2026, 7, 26), "Q", date(2026, 8, 12), "amc", "8-K"),
            (date(2026, 4, 26), "Q", date(2026, 6, 10), "bmo", "8-K")]


def _px(d: date) -> float:
    """100 until the May report, 95 after it, 104.50 after the August one."""
    if d > AUG:
        return 104.5
    return 100.0 if d < MAY else 95.0


BARS = [("NVDA", d, _px(d)) for d in CAL] + [("SPY", d, 500.0) for d in CAL]


class _Res:
    def __init__(self, rows):
        self.result_rows = rows


class _FakeCH:
    def __init__(self, releases):
        self.releases, self.calls = releases, []

    def query(self, sql, parameters=None):
        self.calls.append((sql, parameters or {}))
        if "earnings_projections" in sql:
            return _Res([(date(2026, 10, 25), "Q", date(2026, 11, 18), "amc", "rhythm",
                          date(2026, 7, 26), date(2026, 8, 12))])
        if "earnings_releases" in sql:
            return _Res(self.releases)
        if "corporate_actions" in sql:
            return _Res([])
        if "eod_bars_iex" in sql:
            return _Res(BARS)
        return _Res([])


@pytest.fixture
def ch(request):
    fake = _FakeCH(getattr(request, "param", RELEASES))
    app.dependency_overrides[deps.get_client] = lambda: fake
    yield fake
    app.dependency_overrides.pop(deps.get_client, None)


def _key(plan: str) -> dict:
    key, h = auth.mint_key()
    keys.store(h, plan, f"{plan}@example.com")
    return {"X-API-Key": key}


def test_reactions_shape_and_average(ch):
    r = TestClient(app).get("/v1/earnings-reactions/nvda", headers=_key("internal"))
    assert r.status_code == 200
    body = r.json()
    assert body["symbol"] == "NVDA" and body["horizons"] == [1, 5, 21]
    aug, may = body["releases"]
    assert aug["release_date"] == "2026-08-12" and aug["base_date"] == "2026-08-12"
    assert aug["moves"]["1"] == 0.1 and aug["moves"]["5"] == 0.1
    assert aug["spy"]["5"] == 0.0
    assert may["base_date"] == "2026-06-09" and may["moves"]["1"] == -0.05
    assert body["average"]["1"]["n"] == 2 and body["average"]["1"]["up"] == 1
    assert body["next"] == {"expected_date": "2026-11-18", "session": "amc"}
    assert "IEX" in body["attribution"] and body["attribution_url"]
    assert body["as_of"] == CAL[-1].isoformat()


def test_limit_is_bounded(ch):
    r = TestClient(app).get("/v1/earnings-reactions/NVDA?limit=9", headers=_key("internal"))
    assert r.status_code == 422


@pytest.mark.parametrize("ch", [[]], indirect=True)
def test_no_releases_returns_empty_list(ch):
    body = TestClient(app).get("/v1/earnings-reactions/NVDA", headers=_key("internal")).json()
    assert body["releases"] == []
    assert body["average"] == {"1": None, "5": None, "21": None}


def test_customer_key_is_served(ch):
    r = TestClient(app).get("/v1/earnings-reactions/NVDA", headers=_key("pro"))
    assert r.status_code == 200


def test_foreign_annual_reports_are_not_earnings_releases(ch):
    # A 20-F/40-F is filed months after the results went out on a 6-K: the
    # moves after it are not an earnings reaction.
    TestClient(app).get("/v1/earnings-reactions/TSM", headers=_key("internal"))
    sql = next(q for q, _ in ch.calls if "earnings_releases" in q and "earnings_projections" not in q)
    assert "form NOT IN" in sql and "'20-F'" in sql and "'40-F'" in sql


class _ForeignCH(_FakeCH):
    """A foreign filer: no releases on file, its quarters on 6-Ks."""

    def query(self, sql, parameters=None):
        if "financials_std" in sql:
            self.calls.append((sql, parameters or {}))
            return _Res([(date(2026, 7, 26), "Q2", date(2026, 8, 12)),
                         (date(2025, 7, 26), "Q2", date(2026, 8, 12))])
        return super().query(sql, parameters)


def test_foreign_filer_measures_from_its_6k_results():
    fake = _ForeignCH([])
    app.dependency_overrides[deps.get_client] = lambda: fake
    try:
        body = TestClient(app).get("/v1/earnings-reactions/NBIS", headers=_key("internal")).json()
    finally:
        app.dependency_overrides.pop(deps.get_client, None)
    assert [(r["release_date"], r["form"], r["session"]) for r in body["releases"]] == \
        [("2026-08-12", "6-K", "bmo")]
    sql = next(q for q, _ in fake.calls if "financials_std" in q)
    assert "6-K:%" in sql and "quarterly" in sql
