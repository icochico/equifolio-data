"""GET /v1/benchmarks/institutional-flow: the S&P 500's net 13F flow, as a
percentage of shares, for the Overview to compare a company's flow against."""
from __future__ import annotations

import pytest

pytest.importorskip("fastapi")
chdb = pytest.importorskip("chdb")

from fastapi.testclient import TestClient  # noqa: E402

from src.api import auth, deps, keys, queries  # noqa: E402
from src.api.main import app  # noqa: E402

VANGUARD_500 = queries.SP500_FUND_SERIES


def _session():
    from chdb import session
    s = session.Session()
    s.query("DROP DATABASE IF EXISTS flowbench")
    s.query("CREATE DATABASE flowbench ENGINE = Atomic")
    s.query("USE flowbench")
    s.query("CREATE TABLE etf_holdings (fund_series_id String, period_end Date, holding_ticker String) "
            "ENGINE=MergeTree ORDER BY fund_series_id")
    s.query("CREATE TABLE metric_values (symbol String, metric String, dt Date, period_type String, "
            "value Float64, ingested_at DateTime) ENGINE=MergeTree ORDER BY (metric, symbol, dt)")
    members = [f"M{i}" for i in range(10)]
    s.query("INSERT INTO etf_holdings VALUES " + ",".join(
        [f"('{VANGUARD_500}','2026-06-30','{m}')" for m in members]
        + [f"('{VANGUARD_500}','2026-03-31','OLD')", "('S000999999','2026-06-30','OTHER')"]))
    rows = [f"('{m}','institutional_net_flow_pct','2026-06-30','quarterly',{i}.0,'2026-10-01 00:00:00')"
            for i, m in enumerate(members)]
    # a restated value: the newest row wins
    rows.append("('M0','institutional_net_flow_pct','2026-06-30','quarterly',100.0,'2026-09-01 00:00:00')")
    # not a member, however extreme
    rows.append("('OTHER','institutional_net_flow_pct','2026-06-30','quarterly',900.0,'2026-10-01 00:00:00')")
    # September is still filling up: two members only, so June stays the benchmark
    rows += [f"('M{i}','institutional_net_flow_pct','2026-09-30','quarterly',50.0,'2026-10-12 00:00:00')"
             for i in range(2)]
    s.query("INSERT INTO metric_values VALUES " + ",".join(rows))
    return s


def _run(s, sql, params):
    for k, v in params.items():
        sql = sql.replace("{" + k + ":String}", f"'{v}'").replace("{" + k + ":UInt32}", str(v))
    out = str(s.query(sql, "TabSeparated")).strip()
    return [ln.split("\t") for ln in out.splitlines()]


def test_the_benchmark_is_the_latest_well_covered_quarter_over_the_index_members():
    sql, params = queries.flow_benchmark(min_members=8)
    (period, as_of, n, median, p25, p75), = _run(_session(), sql, params)
    assert period == "2026-06-30" and as_of == "2026-06-30"
    assert int(n) == 10                                  # members only, each once
    assert float(median) == pytest.approx(4.5)           # 0..9, the restated 100 superseded
    assert float(p25) == pytest.approx(2.25) and float(p75) == pytest.approx(6.75)


class _Res:
    def __init__(self, rows):
        self.result_rows = rows


class _FakeCH:
    def __init__(self, rows):
        self.rows = rows

    def query(self, sql, parameters=None):
        return _Res(self.rows)


def _key(plan: str) -> dict:
    key, h = auth.mint_key()
    keys.store(h, plan, f"{plan}@example.com")
    return {"X-API-Key": key}


@pytest.mark.parametrize("plan", ["internal", "free"])
def test_the_route_serves_the_benchmark_with_its_sources(plan):
    from datetime import date
    app.dependency_overrides[deps.get_client] = lambda: _FakeCH(
        [(date(2026, 6, 30), date(2026, 6, 30), 501, 0.51, -0.66, 1.91)])
    try:
        r = TestClient(app).get("/v1/benchmarks/institutional-flow", headers=_key(plan))
    finally:
        app.dependency_overrides.pop(deps.get_client, None)
    assert r.status_code == 200
    b = r.json()
    assert b["index"] == "S&P 500" and b["period"] == "2026-06-30" and b["companies"] == 501
    assert (b["median_pct"], b["p25_pct"], b["p75_pct"]) == (0.51, -0.66, 1.91)
    assert "N-PORT" in b["membership_source"] and "13F" in b["source"]


def test_no_covered_quarter_is_an_empty_benchmark_not_an_error():
    app.dependency_overrides[deps.get_client] = lambda: _FakeCH([(None, None, 0, None, None, None)])
    try:
        r = TestClient(app).get("/v1/benchmarks/institutional-flow", headers=_key("internal"))
    finally:
        app.dependency_overrides.pop(deps.get_client, None)
    assert r.status_code == 200 and r.json()["period"] is None and r.json()["median_pct"] is None


def test_the_holders_route_says_the_quarter_and_each_holders_change():
    from datetime import date
    q, p = date(2026, 9, 30), date(2026, 6, 30)
    rows = [("BERKSHIRE", 1067983, 227.0, 75.0, 24.95, 227.0, q, p, 6197),
            ("NORGES BANK", 1374170, 10.0, 5.0, 2.0, None, q, p, 6197)]
    app.dependency_overrides[deps.get_client] = lambda: _FakeCH(rows)
    try:
        b = TestClient(app).get("/v1/holders/aapl", headers=_key("internal")).json()
        app.dependency_overrides[deps.get_client] = lambda: _FakeCH([])
        none = TestClient(app).get("/v1/holders/zzz", headers=_key("internal")).json()
    finally:
        app.dependency_overrides.pop(deps.get_client, None)
    assert (b["symbol"], b["period"], b["prior_period"], b["filers"]) == ("AAPL", "2026-09-30", "2026-06-30", 6197)
    assert b["holders"][0]["portfolio_pct"] == 24.95 and b["holders"][0]["shares_prior"] == 227.0
    assert b["holders"][1]["shares_prior"] is None
    assert none == {"symbol": "ZZZ", "period": None, "prior_period": None, "filers": 0, "holders": []}
