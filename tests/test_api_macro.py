"""GET /v1/macro, /v1/macro/series/{id} and /v1/macro/rates (macro series spec §5.2)."""
from __future__ import annotations

from datetime import date, datetime

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from src.api import auth, deps, keys  # noqa: E402
from src.api.main import app  # noqa: E402

D = date


def _o(sid, period, value, vintage=None, known=1):
    vintage = vintage or period
    return (sid, period, vintage, value, datetime(vintage.year, vintage.month, vintage.day, 22, 0), known)


ROWS = [
    _o("ust_par_10y", D(2026, 10, 29), 4.90), _o("ust_par_10y", D(2026, 10, 30), 4.94),
    _o("ust_real_10y", D(2026, 10, 29), 2.10), _o("ust_real_10y", D(2026, 10, 30), 2.15),
    _o("ust_par_3m", D(2026, 10, 30), 4.16), _o("effr", D(2026, 10, 30), 3.88),
    _o("cpi", D(2025, 9, 1), 2.9, D(2025, 10, 15)),
    _o("cpi", D(2026, 8, 1), 2.95, D(2026, 9, 11)),
    _o("cpi", D(2026, 9, 1), 3.0, D(2026, 10, 15)), _o("cpi", D(2026, 9, 1), 3.1, D(2026, 11, 14), 0),
]
REAL_10Y_FRIDAY = 2.15
MISMATCH = [r for r in ROWS if not (r[0] == "ust_real_10y" and r[1] == D(2026, 10, 30))]


class _Res:
    def __init__(self, rows):
        self.result_rows = rows


class _FakeCH:
    def __init__(self, rows):
        self.rows = rows

    def query(self, sql, parameters=None):
        p = parameters or {}
        if "macro_observations" in sql:
            return _Res([r for r in self.rows if r[0] in p.get("ids", [r[0]])
                         and p.get("frm", D(1900, 1, 1)) <= r[1] <= p.get("to", D(2100, 1, 1))])
        return _Res([])


def _client(rows):
    app.dependency_overrides[deps.get_client] = lambda: _FakeCH(rows)
    return TestClient(app)


@pytest.fixture
def ch():
    yield
    app.dependency_overrides.pop(deps.get_client, None)


def _key() -> dict:
    key, h = auth.mint_key()
    keys.store(h, "pro", "pro@example.com")
    return {"X-API-Key": key}


def get(path, rows=ROWS):
    r = _client(rows).get(path, headers=_key())
    assert r.status_code == 200, r.text
    return r.json()


def test_rates_on_a_saturday_use_fridays_values_as_fractions(ch):
    body = get("/v1/macro/rates?as_of=2026-10-31")
    assert body["rf_10y"] == {"value": 0.0494, "date": "2026-10-30"}
    assert body["rf_3m"] == {"value": 0.0416, "date": "2026-10-30"}
    assert body["effr"]["value"] == pytest.approx(0.0388)
    assert body["breakeven_10y"]["value"] == pytest.approx(0.0494 - REAL_10Y_FRIDAY / 100)
    assert body["real_10y"]["value"] == pytest.approx(0.0215)


def test_rates_older_than_seven_days_are_null(ch):
    assert get("/v1/macro/rates?as_of=2026-11-09")["rf_10y"] is None


def test_breakeven_needs_both_legs_on_one_date(ch):
    body = get("/v1/macro/rates?as_of=2026-10-31", MISMATCH)
    assert body["breakeven_10y"]["date"] == "2026-10-29"
    assert body["breakeven_10y"]["value"] == pytest.approx(0.0490 - 0.0210)


def test_series_as_of_reads_the_first_vintage(ch):
    pts = get("/v1/macro/series/cpi?as_of=2026-11-01")["points"]
    assert pts[-1]["value"] == 3.0
    assert get("/v1/macro/series/cpi")["points"][-1] == {
        "period": "2026-09-01", "value": 3.1, "released_at": "2026-11-14T22:00:00", "vintage_known": False}


def test_unknown_series_is_404(ch):
    r = _client(ROWS).get("/v1/macro/series/nope", headers=_key())
    assert r.status_code == 404


def test_macro_credits_include_the_bls_notice(ch):
    body = get("/v1/macro?as_of=2026-11-20")
    assert any("BLS.gov cannot vouch" in c for c in body["credits"])
    cpi = next(s for s in body["series"] if s["id"] == "cpi")
    assert cpi["value"] == 3.1 and cpi["change_prior"] == pytest.approx(0.15)
    assert cpi["change_year"] == pytest.approx(0.2)
    assert next(s for s in body["series"] if s["id"] == "ust_par_10y")["value"] == 4.94
    # before the revision, the first print
    early = get("/v1/macro?as_of=2026-11-01")
    assert next(s for s in early["series"] if s["id"] == "cpi")["value"] == 3.0


def test_a_leap_day_a_year_back_does_not_break_the_year_change(ch):
    rows = [_o("ust_par_10y", D(2024, 2, 29), 4.25), _o("ust_par_10y", D(2025, 2, 28), 4.24),
            _o("ust_par_10y", D(2025, 6, 2), 4.45), _o("ust_par_10y", D(2024, 6, 3), 4.40)]
    s = next(x for x in get("/v1/macro?as_of=2025-06-03", rows)["series"] if x["id"] == "ust_par_10y")
    assert s["value"] == 4.45 and s["change_year"] == pytest.approx(0.05)
