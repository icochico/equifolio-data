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


def _r(pe, ptype, field, v, filed, sym="FQ4"):
    return f"('{sym}',1,'x','{pe}','{ptype}',2026,'Q','{field}',{v},'{filed}',1,now(),'','{filed}')"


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
    # A second symbol: one Q4 with quarterly cash and an annual-only equity.
    for pe, filed in [("2025-08-31", "2025-10-08"), ("2025-11-30", "2026-01-12"),
                      ("2026-02-28", "2026-04-08")]:
        vals += [_r(pe, "quarterly", "revenue", 10e6, filed, "MIX"),
                 _r(pe, "quarterly", "shares_diluted", 30e6, filed, "MIX")]
    vals += [_r("2026-05-31", "quarterly", "revenue", 18e6, "2026-07-14", "MIX"),
             _r("2026-05-31", "quarterly", "cash_and_equivalents", 40e6, "2026-07-14", "MIX"),
             _r("2026-05-31", "annual", "cash_and_equivalents", 999e6, "2026-07-27", "MIX"),
             _r("2026-05-31", "annual", "stockholders_equity", 70e6, "2026-07-27", "MIX")]
    # OKLO, 30 June 2026: cash 1,644.7M, short-term investments 820.5M, debt
    # 0.7M; GRAL holds 806M of short-term investments and files no debt line.
    for sym, debt in (("STI", 0.7e6), ("NOD", None)):
        for pe, filed in [("2025-09-30", "2025-11-10"), ("2025-12-31", "2026-02-20"),
                          ("2026-03-31", "2026-05-10"), ("2026-06-30", "2026-08-07")]:
            vals += [_r(pe, "quarterly", "revenue", 1e6, filed, sym),
                     _r(pe, "quarterly", "shares_diluted", 186e6, filed, sym)]
        vals += [_r("2026-06-30", "quarterly", "cash_and_equivalents", 1644.7e6, "2026-08-07", sym),
                 _r("2026-06-30", "quarterly", "short_term_investments", 820.5e6, "2026-08-07", sym)]
        if debt is not None:
            vals += [_r("2026-06-30", "quarterly", "debt_total", debt, "2026-08-07", sym)]
    s.query("INSERT INTO financials_std VALUES " + ",".join(vals))
    out = str(s.query(C._quarterly_snapshot_sql(), "JSONEachRow")).strip()
    parsed = list(map(json.loads, out.splitlines()))
    by = {r["period_end"]: r for r in parsed if r["symbol"] == "FQ4"}
    by["MIX"] = {r["period_end"]: r for r in parsed if r["symbol"] == "MIX"}
    for sym in ("STI", "NOD"):
        by[sym] = {r["period_end"]: r for r in parsed if r["symbol"] == sym}
    return by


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


def test_each_instant_falls_back_on_its_own(rows):
    r = rows["MIX"]["2026-05-31"]
    assert r["cash_and_equivalents"] == 40e6          # the quarterly figure is kept
    assert r["stockholders_equity"] == 70e6           # the annual one fills the gap
    assert r["filed"] == "2026-07-27"                 # visible from the annual row


def test_net_debt_takes_off_short_term_investments_as_the_registry_defines_it(rows):
    """OKLO's enterprise value counted its cash but not the 820M of short-term
    investments beside it, while the served net_debt metric did: EV was 2.73bn
    against 1.91bn on our own net debt. GOOG's was 6% high the same way."""
    r = rows["STI"]["2026-06-30"]
    assert r["net_debt"] == pytest.approx(0.7e6 - 1644.7e6 - 820.5e6)


def test_a_debt_free_filer_carries_its_investments_for_the_enterprise_value(rows):
    r = rows["NOD"]["2026-06-30"]
    assert r["net_debt"] is None                       # no debt line: the snapshot's own rule
    assert r["short_term_investments"] == 820.5e6      # for EV's debt-free fallback
