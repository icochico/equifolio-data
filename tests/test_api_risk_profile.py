"""GET /v1/risk-profile: returns, volatility, beta and drawdown from IEX closes."""
from __future__ import annotations

import math
from datetime import date, timedelta

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from src.api import auth, deps, keys  # noqa: E402
from src.api.main import app  # noqa: E402
from src.ingest import iex_hist  # noqa: E402


def _weekdays(end: date, n: int) -> list[date]:
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


CAL = _weekdays(date.today(), 140)


def _series(sym: str, f) -> list[tuple]:
    return [(sym, d, f(i)) for i, d in enumerate(CAL)]


BARS = (_series("NVDA", lambda i: 100 * math.exp(0.01 * math.sin(i / 3) + 0.001 * i))
        + _series("AMD", lambda i: 50 * math.exp(0.02 * math.cos(i / 5) + 0.0005 * i))
        + _series("SPY", lambda i: 500 * math.exp(0.005 * math.sin(i / 3) + 0.0004 * i)))


class _Res:
    def __init__(self, rows):
        self.result_rows = rows


class _FakeCH:
    def __init__(self):
        self.calls = []

    def query(self, sql, parameters=None):
        self.calls.append((sql, parameters or {}))
        if "corporate_actions" in sql:
            return _Res([])
        if "eod_bars_iex" in sql:
            wanted = set((parameters or {}).get("syms", []))
            return _Res([b for b in BARS if b[0] in wanted])
        return _Res([])


@pytest.fixture
def ch():
    fake = _FakeCH()
    app.dependency_overrides[deps.get_client] = lambda: fake
    yield fake
    app.dependency_overrides.pop(deps.get_client, None)


def _key(plan: str) -> dict:
    key, h = auth.mint_key()
    keys.store(h, plan, f"{plan}@example.com")
    return {"X-API-Key": key}


def _get(qs: str, plan: str = "internal"):
    return TestClient(app).get(f"/v1/risk-profile?{qs}", headers=_key(plan))


def test_rows_for_each_symbol_with_attribution(ch):
    r = _get("symbols=NVDA,AMD&benchmark=SPY")
    assert r.status_code == 200
    body = r.json()
    assert {row["symbol"] for row in body["rows"]} == {"NVDA", "AMD"}
    assert body["benchmark"] == "SPY"
    assert body["attribution"] == iex_hist.ATTRIBUTION and body["attribution_url"]
    nvda = next(x for x in body["rows"] if x["symbol"] == "NVDA")
    assert nvda["bars"] == 140 and nvda["beta_6m"] is not None
    assert nvda["as_of"] == CAL[-1].isoformat()
    assert "corr_6m" not in nvda


def test_symbols_are_trimmed_uppercased_deduplicated_in_order(ch):
    body = _get("symbols=amd, nvda,AMD,").json()
    assert [row["symbol"] for row in body["rows"]] == ["AMD", "NVDA"]


def test_one_batched_price_read(ch):
    _get("symbols=NVDA,AMD&against=NVDA")
    reads = [p for q, p in ch.calls if "eod_bars_iex" in q]
    assert len(reads) == 1 and set(reads[0]["syms"]) == {"NVDA", "AMD", "SPY"}
    assert reads[0]["f"] == date.today() - timedelta(days=200)


def test_against_adds_correlation(ch):
    body = _get("symbols=NVDA,AMD&against=NVDA").json()
    assert all("corr_6m" in row for row in body["rows"])
    nvda = next(x for x in body["rows"] if x["symbol"] == "NVDA")
    assert nvda["corr_6m"] == pytest.approx(1.0)


def test_against_outside_symbols_is_read(ch):
    body = _get("symbols=AMD&against=NVDA").json()
    assert body["rows"][0]["corr_6m"] is not None


def test_unknown_symbol_is_a_row_of_nulls(ch):
    body = _get("symbols=ZZZZ").json()
    assert body["rows"] == [{"symbol": "ZZZZ", "return_1m": None, "return_3m": None,
                             "return_6m": None, "volatility_6m": None, "beta_6m": None,
                             "max_drawdown_6m": None, "as_of": None, "bars": 0}]


def test_empty_symbols_is_422(ch):
    assert _get("symbols=").status_code == 422
    assert _get("symbols=,").status_code == 422


def test_more_than_60_symbols_is_422(ch):
    assert _get("symbols=" + ",".join(f"S{i}" for i in range(61))).status_code == 422
    assert _get("symbols=" + ",".join(f"S{i}" for i in range(60))).status_code == 200


def test_customer_plan_may_read_it(ch):
    assert _get("symbols=NVDA", plan="pro").status_code == 200
