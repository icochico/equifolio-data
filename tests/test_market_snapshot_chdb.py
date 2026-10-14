"""The day's resellable price and the valuation at it, run in ClickHouse (chdb).

The fair value may not read a vendor's price, so the snapshot takes IEX's close
(10 sessions), else the SEC's fails-to-deliver price (45 days), else a 13F mark
(120 days) — and never `eod_bars`, even when a vendor bar is fresher.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

chdb = pytest.importorskip("chdb")

from src.transform import market_snapshot as M  # noqa: E402

AS_OF = date(2026, 10, 14)
D = lambda n: (AS_OF - timedelta(days=n)).isoformat()  # noqa: E731

_DDL = [
    "CREATE TABLE eod_bars_iex (symbol String, dt Date, open Float64, high Float64, low Float64, "
    "close Float64, volume UInt64, adj_close Float64, source String DEFAULT 'iex', "
    "ingested_at DateTime DEFAULT now()) ENGINE=ReplacingMergeTree(ingested_at) ORDER BY (symbol, dt)",
    "CREATE TABLE eod_bars (symbol String, dt Date, open Float64, high Float64, low Float64, "
    "close Float64, volume UInt64, adj_close Float64, source String, ingested_at DateTime DEFAULT now()) "
    "ENGINE=ReplacingMergeTree(ingested_at) ORDER BY (symbol, dt)",
    "CREATE TABLE fails_to_deliver (symbol String, cusip FixedString(9), settlement_date Date, "
    "quantity UInt64, price Float64, description String, ingested_at DateTime DEFAULT now()) "
    "ENGINE=MergeTree ORDER BY (symbol, settlement_date)",
    "CREATE TABLE price_marks (symbol String, dt Date, close Float64, ingested_at DateTime DEFAULT now()) "
    "ENGINE=ReplacingMergeTree(ingested_at) ORDER BY (symbol, dt)",
    "CREATE TABLE financials_std (symbol String, cik UInt64, statement String, period_end Date, "
    "period_type String, fy UInt16, fp String, field String, value Float64, filed Date, "
    "map_version UInt32 DEFAULT 1, ingested_at DateTime DEFAULT now(), tag String DEFAULT '', "
    "first_filed Date) ENGINE=MergeTree ORDER BY (symbol, period_end, field, filed)",
    "CREATE TABLE adr_ratios (symbol String, ratio Float64, ingested_at DateTime DEFAULT now()) "
    "ENGINE=ReplacingMergeTree(ingested_at) ORDER BY symbol",
]

_QUARTERS = ["2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30"]


def _company(sym: str, diluted: float, ni_q: float, cover: float | None = None,
             debt: bool = True) -> list[str]:
    """Four filed quarters: revenue 1e9, the given net income, a balance sheet."""
    rows = []
    for pe in _QUARTERS:
        filed = (date.fromisoformat(pe) + timedelta(days=40)).isoformat()
        flows = {"revenue": 1e9, "net_income": ni_q, "operating_income": ni_q * 1.2,
                 "depreciation_amortization": 1e8, "operating_cash_flow": ni_q * 1.1, "capex": 5e7,
                 "pretax_income": ni_q * 1.25, "interest_expense": 1e7, "shares_diluted": diluted,
                 "eps_diluted": ni_q / diluted}
        bal = {"stockholders_equity": 5e9, "total_assets": 1e10, "total_liabilities": 5e9,
               "cash_and_equivalents": 1e9, "debt_total": 2e9, "current_assets": 3e9,
               "current_liabilities": 2e9, "retained_earnings": 1e9}
        if not debt:
            del bal["debt_total"]
        for f, v in flows.items():
            st = "income" if f not in ("operating_cash_flow", "capex", "depreciation_amortization") else "cashflow"
            rows.append(f"('{sym}',1,'{st}','{pe}','quarterly',2026,'Q','{f}',{v},'{filed}',1,now(),'','{filed}')")
        for f, v in bal.items():
            rows.append(f"('{sym}',1,'balance','{pe}','quarterly',2026,'Q','{f}',{v},'{filed}',1,now(),'','{filed}')")
        if cover:
            rows.append(f"('{sym}',1,'dei','{pe}','quarterly',2026,'Q','shares_outstanding',{cover},"
                        f"'{filed}',1,now(),'','{filed}')")
    return rows


@pytest.fixture(scope="module")
def snap():
    from chdb import session
    s = session.Session()
    s.query("DROP DATABASE IF EXISTS mktsnap")
    s.query("CREATE DATABASE mktsnap ENGINE = Atomic")
    s.query("USE mktsnap")
    for ddl in _DDL:
        s.query(ddl)
    fin = []
    for sym in ("IEXCO", "STALE", "MARKONLY", "OLD"):
        fin += _company(sym, 1e8, 1e8)
    fin += _company("ADR", 1e9, 2.5e8)              # TTM net income 1e9 on 1e9 ordinary shares
    fin += _company("ONECLASS", 1e9, 1e8, cover=1e8)  # the cover lists one class of several
    fin += _company("NODEBT", 1e8, 1e8, debt=False)    # files no debt line at all
    s.query("INSERT INTO financials_std VALUES " + ",".join(fin))
    s.query("INSERT INTO adr_ratios (symbol, ratio) VALUES ('ADR', 5)")
    # A session calendar: IEX traded every weekday of the last month.
    days = [AS_OF - timedelta(days=i) for i in range(1, 31) if (AS_OF - timedelta(days=i)).weekday() < 5]
    bars = [f"('ZZZ','{d.isoformat()}',1,1,1,1,1,1,'iex',now())" for d in days]
    bars += [f"('IEXCO','{D(1)}',50,50,50,50,100,50,'iex',now())",
             f"('ADR','{D(1)}',100,100,100,100,100,100,'iex',now())",
             f"('ONECLASS','{D(1)}',30,30,30,30,100,30,'iex',now())",
             f"('NODEBT','{D(1)}',40,40,40,40,100,40,'iex',now())",
             # 20 days old: beyond 10 sessions
             f"('STALE','{D(20)}',9,9,9,9,100,9,'iex',now())"]
    s.query("INSERT INTO eod_bars_iex VALUES " + ",".join(bars))
    s.query(f"INSERT INTO eod_bars VALUES ('STALE','{D(1)}',99,99,99,99,1,99,'yahoo',now()),"
            f"('OLD','{D(1)}',99,99,99,99,1,99,'yahoo',now())")
    s.query(f"INSERT INTO fails_to_deliver (symbol, cusip, settlement_date, quantity, price, description) "
            f"VALUES ('STALE','000000000','{D(30)}',100,10,'x')")
    s.query(f"INSERT INTO price_marks (symbol, dt, close) VALUES ('MARKONLY','{D(100)}',20),"
            f"('OLD','{D(200)}',20)")
    out = str(s.query(M.valuation_sql(AS_OF.isoformat()), "JSONEachRow")).strip()
    import json
    return {r["symbol"]: r for r in map(json.loads, out.splitlines())}


def test_iex_first(snap):
    assert snap["IEXCO"]["price_source"] == "iex" and snap["IEXCO"]["price"] == 50


def test_an_old_iex_close_falls_to_fails_to_deliver_never_to_a_vendor_close(snap):
    # 20 days is beyond ten sessions; the vendor's fresher 99 is never read.
    assert snap["STALE"]["price_source"] == "ftd" and snap["STALE"]["price"] == 10
    assert snap["STALE"]["price_date"] == D(31)   # a fail prints the prior day's close


def test_a_13f_mark_within_120_days(snap):
    assert snap["MARKONLY"]["price_source"] == "13f_mark" and snap["MARKONLY"]["price"] == 20


def test_nothing_within_120_days_is_no_price(snap):
    assert "OLD" not in snap or snap["OLD"]["price"] is None


def test_an_ads_is_valued_on_the_ads_basis(snap):
    # 1e9 ordinary = 2e8 ADS at $100 -> $20bn; P/E 20, not 100.
    assert snap["ADR"]["market_cap"] == pytest.approx(2e10)
    assert snap["ADR"]["pe"] == pytest.approx(20.0)


def test_a_cover_listing_one_class_does_not_shrink_market_value(snap):
    assert snap["ONECLASS"]["market_cap"] == pytest.approx(30 * 1e9)


def test_every_view_is_inlined():
    sql = M.valuation_sql(AS_OF.isoformat())
    for view in ("FROM prices", "FROM fundamentals_snapshot\n", "FROM cover_shares\n"):
        assert view not in sql


def test_no_vendor_bar_is_ever_read():
    sql = M.valuation_sql(AS_OF.isoformat())
    assert "eod_bars " not in sql and "eod_bars\n" not in sql and "eod_bars)" not in sql


def test_a_company_with_no_debt_line_has_its_cash_taken_off(snap):
    # No debt tag is no debt, as the backtest reads it: EV = $4bn - $1bn cash.
    assert snap["NODEBT"]["enterprise_value"] == pytest.approx(4e9 - 1e9)
    assert snap["NODEBT"]["ev_revenue"] == pytest.approx(3e9 / 4e9)


def test_debt_is_added_where_it_is_filed(snap):
    assert snap["IEXCO"]["enterprise_value"] == pytest.approx(5e9 + 2e9 - 1e9)
