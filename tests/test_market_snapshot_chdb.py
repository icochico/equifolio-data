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
    # The as-adjusted balances of new listings (042), read by the snapshot.
    "CREATE TABLE prospectus_financials (symbol String, source String, period_end Date, "
    "period_type String, field String, value Float64, ipo_date Date, as_of Date) "
    "ENGINE=ReplacingMergeTree(as_of) ORDER BY (symbol, field, period_type, period_end)",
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
    "CREATE TABLE corporate_actions (symbol String, dt Date, kind String, amount Float64, "
    "ingested_at DateTime DEFAULT now()) ENGINE=ReplacingMergeTree(ingested_at) ORDER BY (symbol, dt, kind)",
    # What security_lines reads to tell an issuer's common stock from its other lines.
    "CREATE TABLE company_profiles (symbol String, cik UInt32) ENGINE=MergeTree ORDER BY symbol",
    "CREATE TABLE class_shares (symbol String, cik UInt64, shares Float64, total_shares Float64, "
    "as_of Date) ENGINE=MergeTree ORDER BY symbol",
    "CREATE TABLE snap_13f_holder_counts (symbol String, period_end Date, n UInt64) "
    "ENGINE=MergeTree ORDER BY symbol",
]

_QUARTERS = ["2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30"]


def _company(sym: str, diluted: float, ni_q: float, cover: float | None = None,
             debt: bool = True, basic: float | None = None) -> list[str]:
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
        if basic:
            flows["shares_basic"] = basic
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
def db():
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
    # Core Scientific, Q3 2026: 322.2M on the cover, 327.7M weighted basic,
    # 469.0M diluted with its convertible notes if-converted.
    fin += _company("CONVERT", 469.006e6, 1e8, cover=322.2362e6, basic=327.7e6)
    # Soluna: the common SLNH and its 9% preferred SLNHP share CIK 64463 and
    # its filings (244.59M common shares).
    for sym in ("SLNH", "SLNHP"):
        fin += _company(sym, 244.590575e6, 1e7, cover=244.590575e6)
    # Applied Digital: subsidiary preferred in temporary equity, as redeemable NCI.
    # UPC: an Up-C whose redeemable units pair with Class B shares on its cover.
    for sym in ("MEZZ", "UPC"):
        fin += _company(sym, 1e8, 1e8)
        for pe in _QUARTERS:
            filed = (date.fromisoformat(pe) + timedelta(days=40)).isoformat()
            fin.append(f"('{sym}',1,'balance','{pe}','quarterly',2026,'Q',"
                       f"'redeemable_noncontrolling_interest',2.0109e9,'{filed}',1,now(),'','{filed}')")
    for sym, cik, basic in (("QNT", 77, 36.807e6), ("DUAL", 78, 265e6), ("JV", 79, 38.55e6),
                            ("ONEA", 80, 1e8)):
        rows = [r.replace(f"('{sym}',1,", f"('{sym}',{cik},").replace("'stockholders_equity',5000000000.0", "'stockholders_equity',454.091e6")
                for r in _company(sym, basic, -1e8, cover=265.816e6, basic=basic)]
        fin += rows
        for pe in _QUARTERS:
            filed = (date.fromisoformat(pe) + timedelta(days=40)).isoformat()
            fin.append(f"('{sym}',{cik},'balance','{pe}','quarterly',2026,'Q','minority_interest',"
                       f"2465.745e6,'{filed}',1,now(),'','{filed}')")
    s.query("INSERT INTO financials_std VALUES " + ",".join(fin))
    s.query("INSERT INTO company_profiles VALUES ('SLNH', 64463), ('SLNHP', 64463), ('IEXCO', 1)")
    s.query("INSERT INTO class_shares (symbol, cik) VALUES ('UPC', 9)")
    # Quantinuum: 45.6M Class A of 265.8M shares, Class A's equity $454M beside
    # the partners' $2,466M. DUAL counts both its classes in its basic shares.
    s.query("INSERT INTO class_shares VALUES ('QNT', 77, 45.56e6, 265.816e6, '2026-08-10'), "
            "('DUAL', 78, 45.56e6, 265.816e6, '2026-08-10'), "
            "('JV', 79, 35.98e6, 41.35e6, '2026-08-10'), "
            "('ONEA', 80, 1e8, 2e8, '2026-08-10'), ('ONEB', 80, 1e8, 2e8, '2026-08-10')")
    s.query("INSERT INTO snap_13f_holder_counts VALUES ('SLNH', '2026-06-30', 101), "
            "('SLNHP', '2026-06-30', 3)")
    s.query("INSERT INTO adr_ratios (symbol, ratio) VALUES ('ADR', 5)")
    # A session calendar: IEX traded every weekday of the last month.
    days = [AS_OF - timedelta(days=i) for i in range(1, 31) if (AS_OF - timedelta(days=i)).weekday() < 5]
    bars = [f"('ZZZ','{d.isoformat()}',1,1,1,1,1,1,'iex',now())" for d in days]
    bars += [f"('IEXCO','{D(1)}',50,50,50,50,100,50,'iex',now())",
             f"('ADR','{D(1)}',100,100,100,100,100,100,'iex',now())",
             f"('ONECLASS','{D(1)}',30,30,30,30,100,30,'iex',now())",
             f"('NODEBT','{D(1)}',40,40,40,40,100,40,'iex',now())",
             f"('CONVERT','{D(1)}',12.72,12.72,12.72,12.72,100,12.72,'iex',now())",
             f"('MEZZ','{D(1)}',50,50,50,50,100,50,'iex',now())",
             f"('UPC','{D(1)}',50,50,50,50,100,50,'iex',now())",
             f"('QNT','{D(1)}',64.01,64.01,64.01,64.01,100,64.01,'iex',now())",
             f"('DUAL','{D(1)}',64.01,64.01,64.01,64.01,100,64.01,'iex',now())",
             f"('SLNH','{D(1)}',0.5465,0.5465,0.5465,0.5465,100,0.5465,'iex',now())",
             f"('SLNHP','{D(1)}',11,11,11,11,100,11,'iex',now())",
             # 20 days old: beyond 10 sessions
             f"('STALE','{D(20)}',9,9,9,9,100,9,'iex',now())"]
    s.query("INSERT INTO eod_bars_iex VALUES " + ",".join(bars))
    s.query(f"INSERT INTO eod_bars VALUES ('STALE','{D(1)}',99,99,99,99,1,99,'yahoo',now()),"
            f"('OLD','{D(1)}',99,99,99,99,1,99,'yahoo',now())")
    s.query(f"INSERT INTO fails_to_deliver (symbol, cusip, settlement_date, quantity, price, description) "
            f"VALUES ('STALE','000000000','{D(30)}',100,10,'x')")
    s.query(f"INSERT INTO price_marks (symbol, dt, close) VALUES ('MARKONLY','{D(100)}',20),"
            f"('OLD','{D(200)}',20)")
    return s


@pytest.fixture(scope="module")
def snap(db):
    import json
    out = str(db.query(M.valuation_sql(AS_OF.isoformat()), "JSONEachRow")).strip()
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
    """No vendor price, that is: which of an issuer's lines is its common
    stock reads only whether a line has a bar lately (security_lines)."""
    from src.transform import security_lines
    sql = M.valuation_sql(AS_OF.isoformat()).replace(security_lines.NON_COMMON_SQL, "")
    assert "eod_bars " not in sql and "eod_bars\n" not in sql and "eod_bars)" not in sql
    assert "close" not in security_lines.NON_COMMON_SQL


def test_a_company_with_no_debt_line_has_its_cash_taken_off(snap):
    # No debt tag is no debt, as the backtest reads it: EV = $4bn - $1bn cash.
    assert snap["NODEBT"]["enterprise_value"] == pytest.approx(4e9 - 1e9)
    assert snap["NODEBT"]["ev_revenue"] == pytest.approx(3e9 / 4e9)


def test_debt_is_added_where_it_is_filed(snap):
    assert snap["IEXCO"]["enterprise_value"] == pytest.approx(5e9 + 2e9 - 1e9)
    # An Up-C's units are its Class B shares, already in the cover count.
    assert snap["UPC"]["enterprise_value"] == pytest.approx(5e9 + 2e9 - 1e9)


def test_an_iex_session_window_is_anchored_to_the_day(db):
    # The IEX branch reads the last ten sessions on file AND the last sixteen
    # days: if the ingest stalls, old IEX closes are not priced as current.
    s = db
    later = (AS_OF + timedelta(days=30)).isoformat()
    out = str(s.query(f"SELECT symbol, source FROM ({M.latest_close_sql(later)}) WHERE symbol='IEXCO'",
                      "TabSeparated")).strip()
    assert out == ""


import polars as pl  # noqa: E402


def _val(**kw):
    base = {"symbol": ["SPLT"], "price": [50.0], "price_date": [date(2026, 10, 13)], "price_source": ["iex"],
            "shares_known": [date(2026, 8, 1)], "market_cap": [5e9], "enterprise_value": [6e9], "pe": [10.0],
            "ps": [2.0], "pfcf": [12.0], "ev_ebitda": [8.0], "ev_revenue": [2.4], "price_to_book": [3.0]}
    base.update(kw)
    return pl.DataFrame(base)


def test_a_split_sized_move_after_the_filed_count_withholds_the_valuation():
    # NVDA's 10-for-1 before the 10-Q that restated its count, or Corteva's
    # separation (a 6.2x overnight fall on 1 Oct 2026): one IEX move by about a
    # split ratio cannot say which. The price stands; the per-share basis does
    # not, so market value and multiples wait for the next filing.
    jumps = pl.DataFrame({"symbol": ["SPLT"], "dt": [date(2026, 9, 10)], "ratio": [10.0]})
    out = M.flag_pending_splits(_val(), jumps).row(0, named=True)
    assert out["split_factor"] == 10.0 and out["price"] == 50.0
    for c in ("market_cap", "enterprise_value", "pe", "ps", "pfcf", "ev_ebitda", "ev_revenue", "price_to_book"):
        assert out[c] is None, c


def test_a_move_the_filed_count_already_reflects_changes_nothing():
    jumps = pl.DataFrame({"symbol": ["SPLT"], "dt": [date(2026, 7, 10)], "ratio": [10.0]})
    out = M.flag_pending_splits(_val(), jumps).row(0, named=True)
    assert out["split_factor"] == 1.0 and out["market_cap"] == 5e9


def test_a_crash_that_is_no_split_ratio_is_not_a_split():
    jumps = pl.DataFrame({"symbol": ["SPLT"], "dt": [date(2026, 9, 10)], "ratio": [1.83]})
    out = M.flag_pending_splits(_val(), jumps).row(0, named=True)
    assert out["split_factor"] == 1.0 and out["pe"] == 10.0


def test_a_lens_failure_leaves_the_snapshot_standing(monkeypatch):
    # The lens is one input among many: a ClickHouse error in its panel must
    # not cost every stock its price and multiples for the day.
    def boom(*a, **k):
        raise RuntimeError("panel query failed")
    from src.transform import book_lens
    monkeypatch.setattr(book_lens, "load", boom)
    val = pl.DataFrame({"symbol": ["A"], "price": [10.0], "market_cap": [1e9]})
    out = M.lens_or_empty(None, AS_OF, val)
    assert out.height == 0 and set(M.BOOK_LENS_COLUMNS) <= set(out.columns)


def test_a_convertible_issuers_cover_is_its_market_value(snap):
    # Tested against the basic count, the cover is not partial: $4.10bn, not
    # $5.97bn on the if-converted diluted count.
    assert snap["CONVERT"]["market_cap"] == pytest.approx(12.72 * 322.2362e6)


def test_a_preferred_line_gets_no_market_value_and_the_common_keeps_its_own(snap):
    # SLNHP read $2.69bn: Soluna's common share count at the preferred's $11.00.
    assert snap["SLNHP"]["price"] == 11 and snap["SLNHP"]["market_cap"] is None
    assert snap["SLNHP"]["pe"] is None and snap["SLNHP"]["enterprise_value"] is None
    assert snap["SLNH"]["market_cap"] == pytest.approx(0.5465 * 244.590575e6)


def test_enterprise_value_adds_redeemable_noncontrolling_interest(snap):
    # $5bn market cap + $2bn debt - $1bn cash + $2.01bn redeemable NCI.
    assert snap["MEZZ"]["enterprise_value"] == pytest.approx(5e9 + 2e9 - 1e9 + 2.0109e9)
    assert snap["IEXCO"]["enterprise_value"] == pytest.approx(5e9 + 2e9 - 1e9)
    # An Up-C's units are its Class B shares, already in the cover count.
    assert snap["UPC"]["enterprise_value"] == pytest.approx(5e9 + 2e9 - 1e9)


def test_a_market_value_no_company_has_is_withheld():
    """Berkshire's A shares were served at $1.05 quadrillion, P/E 12,267."""
    import polars as pl

    from src.transform import market_snapshot as ms

    val = pl.DataFrame({"symbol": ["BRK-A", "OK"], "price": [747005.0, 10.0]}).with_columns(
        *(pl.Series(c, [1.05e15, 5e9]) for c in ms._ON_SHARE_COUNT))
    got = ms.drop_impossible(val)
    assert got["market_cap"].to_list() == [None, 5e9] and got["pe"].to_list() == [None, 5e9]
    assert got["price"].to_list() == [747005.0, 10.0]


def test_a_class_iex_does_not_quote_is_priced_from_the_one_it_converts_into(db):
    # Berkshire's A had only a 13F mark, 15% behind the market.
    def close():
        return str(db.query(f"SELECT symbol, close, source FROM ({M.latest_close_sql(AS_OF.isoformat())}) "
                            "WHERE symbol LIKE 'BRK%' ORDER BY symbol", "TabSeparated")).split()

    db.query(f"INSERT INTO price_marks (symbol, dt, close) VALUES ('BRK-A','{AS_OF - timedelta(days=80)}',747005)")
    try:
        assert close() == ["BRK-A", "747005", "13f_mark"]
        db.query("INSERT INTO eod_bars_iex (symbol, dt, close) VALUES "
                 f"('BRK-B','{AS_OF - timedelta(days=1)}',588.2)")
        assert close() == ["BRK-A", "882300", "iex_class", "BRK-B", "588.2", "iex"]
    finally:
        db.query("DELETE FROM eod_bars_iex WHERE symbol = 'BRK-B'")
        db.query("DELETE FROM price_marks WHERE symbol = 'BRK-A'")


def test_an_up_c_is_priced_over_the_whole_companys_book(snap):
    """Quantinuum, 24 December 2026: 265.816M shares of every class at $64.01
    over Class A's $454M read 37x book; with the partners' $2,466M, 5.8x."""
    assert snap["QNT"]["price_to_book"] == pytest.approx(265.816e6 * 64.01 / (454.091e6 + 2465.745e6))
    # Both classes of a dual-class company are in its basic count and its equity.
    assert snap["DUAL"]["price_to_book"] == pytest.approx(265.816e6 * 64.01 / 454.091e6)


def test_a_joint_ventures_partner_does_not_make_an_up_c(db):
    from metrics.engine.executors import UP_C_SQL
    names = str(db.query(UP_C_SQL, "TabSeparated")).split()
    # Watsco (JV) has restricted shares between its counts; ONEA and ONEB are
    # both classes of one issuer, each traded.
    assert names == ["QNT"]
