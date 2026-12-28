"""Top Investors' tables and the queries over them, against a real ClickHouse engine (chdb)."""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import pytest

chdb = pytest.importorskip("chdb")

from src.api import investors as api  # noqa: E402

DDL = Path(__file__).parent.parent / "src/db/clickhouse/ddl/065_investors.sql"


class _Result:
    def __init__(self, names, rows):
        self.column_names, self.result_rows = names, rows


class _Client:
    """Enough of clickhouse-connect for the module, over a chdb session."""

    def __init__(self, s):
        self.s = s

    def query(self, sql, parameters=None):
        for k, v in (parameters or {}).items():
            lit = "[" + ",".join(f"'{x}'" if isinstance(x, date) else repr(x) for x in v) + "]" if isinstance(v, list) else f"'{v}'" if isinstance(v, (str, date)) else str(v)
            for kind in ("Array(UInt64)", "Array(String)", "Array(Date)", "UInt64", "UInt32", "Float64", "String", "Date"):
                sql = sql.replace("{" + f"{k}:{kind}" + "}", f"toDate({lit})" if kind == "Date" else lit)
        r = json.loads(str(self.s.query(sql, "JSONCompact")))
        return _Result([m["name"] for m in r["meta"]], [
            tuple(date.fromisoformat(v) if v and "Date" in m["type"] and "Time" not in m["type"] else v
                  for v, m in zip(row, r["meta"], strict=True)) for row in r["data"]])


@pytest.fixture
def client():
    from chdb import session

    s = session.Session()
    s.query("DROP DATABASE IF EXISTS inv")
    s.query("CREATE DATABASE inv ENGINE = Atomic")
    s.query("USE inv")
    text = re.sub(r"--.*", "", DDL.read_text())
    for q in filter(str.strip, text.split(";")):
        s.query(q)
    s.query("CREATE TABLE eod_bars (symbol String, dt Date, close Float64, adj_close Float64) ENGINE = ReplacingMergeTree ORDER BY (symbol, dt)")
    s.query("INSERT INTO eod_bars VALUES ('SPY','2021-12-24',50,50),('SPY','2023-12-22',80,80),('SPY','2025-12-24',100,100),"
            "('SPY','2025-12-31',99,99),('SPY','2026-12-24',110,110)")
    return _Client(s)


def _summary(c, cik, *, ret, value=2e9, least=20, top=30.0, period="2026-09-30"):
    c.s.query("INSERT INTO investor_summary (holder_cik, name, period_end, filed, value, positions, top10_pct, first_period, quarters, "
              "min_positions, covered, ret_1y, copied_1y, top, as_of) VALUES "
              f"({cik}, 'MANAGER {cik} LLC', '{period}', '2026-11-14', {value}, 25, 60, '2021-09-30', 21, {least}, 1, {ret}, {ret} / 2, "
              f"[('AAPL', 'APPLE INC', {top})], '2026-12-24')")


def test_the_ddl_makes_every_table(client):
    names = {r[0] for r in client.query("SELECT name FROM system.tables WHERE database = 'inv'").result_rows}
    assert {"investor_positions", "investor_securities", "investor_curve", "investor_summary", "investor_people", "official_filings",
            "official_trades", "official_holdings", "official_positions", "official_summary"} <= names


def test_who_is_ranked(client):
    _summary(client, 1, ret=20)
    _summary(client, 2, ret=5)
    _summary(client, 3, ret=900, value=5e8)            # too small
    _summary(client, 4, ret=900, least=3)              # was three stocks once
    _summary(client, 5, ret=900, top=70.0)             # one bet
    _summary(client, 6, ret=900, period="2025-09-30")  # stopped filing
    _summary(client, 7, ret="NULL")                    # not measured
    got = api.ranking(client, "1y", "all", False, 1e9, 10)
    assert [r["cik"] for r in got["rows"]] == [1, 2] and got["ranked"] == 2
    assert got["benchmark"] == pytest.approx(10) and got["beat_pct"] == 50
    assert got["rows"][0]["name"] == "Manager 1 LLC" and got["rows"][0]["id"] == "cik-1"
    assert [r["copied"]["1y"] for r in api.ranking(client, "1y", "all", True, 1e9, 10)["rows"]] == [10, 2.5]


def test_the_short_periods_are_read_off_the_curve(client):
    for c in (1, 2, 3):
        _summary(client, c, ret=5)
    client.s.query("INSERT INTO eod_bars VALUES ('SPY','2026-06-24',100,100),('SPY','2026-06-30',100,100),('SPY','2026-09-30',105,105)")
    client.s.query("INSERT INTO investor_curve VALUES (1,'2026-06-24',90,NULL),(1,'2026-06-30',100,50),(1,'2026-09-30',130,60),(1,'2026-12-24',99,70),"
                   "(2,'2026-06-24',100,10),(2,'2026-06-30',100,NULL),(2,'2026-09-30',101,20),(2,'2026-12-24',150,30),(3,'2026-09-30',1,1),(3,'2026-12-24',9,9)")
    got = api.ranking(client, "1q", "all", False, 1e9, 10)
    assert [(r["cik"], round(r["return"])) for r in got["rows"]] == [(1, 30), (2, 1)] and got["ranked"] == 2
    assert got["benchmark"] == pytest.approx(5) and got["beat_pct"] == 50 and (str(got["from"]), str(got["to"])) == ("2026-06-30", "2026-09-30")
    half = api.ranking(client, "6m", "all", False, 1e9, 10)
    assert [(r["cik"], round(r["return"])) for r in half["rows"]] == [(2, 50), (1, 10)] and half["benchmark"] == pytest.approx(10)
    # Followed from the filings: only who can be followed on both days.
    assert [(r["cik"], round(r["return"])) for r in api.ranking(client, "1q", "all", True, 1e9, 10)["rows"]] == [(1, 20)]
    assert [r["return"] for r in api.ranking(client, "1y", "all", False, 1e9, 1)["rows"]] == [5]


def test_the_well_known_are_ranked_whatever_their_size(client):
    _summary(client, 1067983, ret=9, value=3e11)
    _summary(client, 1, ret=20)
    got = api.ranking(client, "1y", "known", False, 1e9, 10)
    assert [r["id"] for r in got["rows"]] == ["warren-buffett"]


def test_nobody_by_that_name(client):
    assert api.detail(client, "nobody") is None and api.detail(client, "cik-99") is None
