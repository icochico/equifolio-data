"""Fiscal-Q4 balance sheets: filed only in the 10-K, as annual rows."""
from __future__ import annotations

import json

import pytest

chdb = pytest.importorskip("chdb")

from src.load import compute as C  # noqa: E402

_FIN = ("CREATE TABLE financials_std (symbol String, cik UInt64, statement String, period_end Date, "
        "period_type String, fy UInt16, fp String, field String, value Float64, filed Date, "
        "map_version UInt32 DEFAULT 1, ingested_at DateTime DEFAULT now(), tag String DEFAULT '', "
        "first_filed Date) ENGINE=MergeTree ORDER BY (symbol, period_end, field, filed)")


def _r(pe, ptype, field, v, filed):
    return f"('FQ4',1,'x','{pe}','{ptype}',2026,'Q','{field}',{v},'{filed}',1,now(),'','{filed}')"


@pytest.fixture(scope="module")
def rows():
    from chdb import session
    s = session.Session()
    s.query("DROP DATABASE IF EXISTS snapinst")
    s.query("CREATE DATABASE snapinst ENGINE = Atomic")
    s.query("USE snapinst")
    s.query(_FIN)
    q = [("2025-08-31", "2025-10-08"), ("2025-11-30", "2026-01-12"), ("2026-02-28", "2026-04-08")]
    vals = []
    for pe, filed in q:
        vals += [_r(pe, "quarterly", "revenue", 10e6, filed),
                 _r(pe, "quarterly", "cash_and_equivalents", 50e6, filed),
                 _r(pe, "quarterly", "shares_diluted", 30e6, filed)]
    # Fiscal Q4: revenue from the earnings flash on 14 July; the balance sheet
    # only in the 10-K, on 27 July, as annual rows.
    vals += [_r("2026-05-31", "quarterly", "revenue", 18e6, "2026-07-14"),
             _r("2026-05-31", "quarterly", "shares_diluted", 30e6, "2026-07-14"),
             _r("2026-05-31", "annual", "cash_and_equivalents", 116e6, "2026-07-27"),
             _r("2026-05-31", "annual", "debt_total", 20e6, "2026-07-27"),
             _r("2026-05-31", "annual", "stockholders_equity", 219e6, "2026-07-27"),
             # An annual figure for a period whose 10-Q filed its own: the 10-Q wins.
             _r("2026-02-28", "annual", "cash_and_equivalents", 999e6, "2026-07-27")]
    s.query("INSERT INTO financials_std VALUES " + ",".join(vals))
    out = str(s.query(C._quarterly_snapshot_sql(), "JSONEachRow")).strip()
    return {r["period_end"]: r for r in map(json.loads, out.splitlines())}


def test_a_fiscal_q4_takes_its_balance_sheet_from_the_annual_row(rows):
    r = rows["2026-05-31"]
    assert r["cash_and_equivalents"] == 116e6
    assert r["stockholders_equity"] == 219e6
    assert r["net_debt"] == 20e6 - 116e6


def test_a_period_with_its_own_quarterly_balance_sheet_keeps_it(rows):
    assert rows["2026-02-28"]["cash_and_equivalents"] == 50e6
    assert rows["2026-02-28"]["filed"] == "2026-04-08"


def test_fallback_fields_are_visible_from_the_10k(rows):
    # Not from the flash: the 10-K's cash was not public on 14 July.
    assert rows["2026-05-31"]["filed"] == "2026-07-27"


def test_flows_stay_quarterly(rows):
    assert rows["2026-05-31"]["ttm_revenue"] == 48e6
