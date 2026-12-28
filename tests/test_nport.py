"""Fund holdings from SEC Form N-PORT."""
from __future__ import annotations

import datetime
import json

import pytest

from src.api import queries
from src.ingest.nport import parse_fund_tickers, quarter_name, recent_quarters

pl = pytest.importorskip("polars")

from src.ingest import nport  # noqa: E402
from src.ingest.nport import holdings_frame  # noqa: E402


def test_quarter_filenames():
    assert quarter_name(2026, 2) == "2026q2_nport.zip"
    assert quarter_name(2025, 4) == "2025q4_nport.zip"
    with pytest.raises(ValueError, match="quarter must be 1-4"):
        quarter_name(2026, 0)


def test_recent_quarters_skips_the_unpublished_one():
    """N-PORT is released a quarter in arrears."""
    assert recent_quarters(2, datetime.date(2026, 9, 2)) == [(2026, 2), (2026, 1)]
    assert recent_quarters(1, datetime.date(2026, 1, 5)) == [(2025, 4)]


def test_every_share_class_is_kept():
    """A series has A/C/I/ETF classes that all hold the same portfolio, so
    collapsing to one ticker would have to pick a winner with no basis."""
    payload = json.dumps({
        "fields": ["cik", "seriesId", "classId", "symbol"],
        "data": [[36405, "S000002839", "C000092055", "VOO"],
                 [36405, "S000002839", "C000000001", "VFIAX"],
                 [0, "", "", ""]],
    })
    rows = parse_fund_tickers(payload)
    assert {r["ticker"] for r in rows} == {"VOO", "VFIAX"}
    assert {r["series_id"] for r in rows} == {"S000002839"}


def _tables(holding_rows):
    submission = pl.DataFrame([
        {"ACCESSION_NUMBER": "A1", "REPORT_DATE": "31-MAR-2026",
         "REPORT_ENDING_PERIOD": "30-NOV-2026"},
        {"ACCESSION_NUMBER": "A2", "REPORT_DATE": "bogus",
         "REPORT_ENDING_PERIOD": "31-MAR-2026"},
    ])
    fund_info = pl.DataFrame([
        {"ACCESSION_NUMBER": "A1", "SERIES_ID": "S000004310",
         "SERIES_NAME": "iShares Core S&P 500 ETF"},
        {"ACCESSION_NUMBER": "A2", "SERIES_ID": "S000000002", "SERIES_NAME": "Other"},
    ])
    identifiers = pl.DataFrame([
        {"HOLDING_ID": "H1", "IDENTIFIER_TICKER": ""},
        {"HOLDING_ID": "H2", "IDENTIFIER_TICKER": "ZZZZ"},
    ])
    return submission, fund_info, pl.DataFrame(holding_rows), identifiers


def _holding(**kw):
    row = {"ACCESSION_NUMBER": "A1", "HOLDING_ID": "H1", "ISSUER_NAME": "Apple, Inc.",
           "ISSUER_CUSIP": "037833100", "BALANCE": "100", "CURRENCY_VALUE": "25379",
           "PERCENTAGE": "6.65", "ASSET_CAT": "EC"}
    row.update(kw)
    return row


def test_the_cusip_resolves_the_ticker_that_nport_leaves_blank():
    """`IDENTIFIER_TICKER` is populated on a minority of rows — iShares files
    ISIN and CUSIP and leaves it empty — while ISSUER_CUSIP is always there."""
    out = holdings_frame(*_tables([_holding()]), {"037833100": "AAPL"})
    assert out["holding_ticker"].to_list() == ["AAPL"]
    assert out["fund_series_id"].to_list() == ["S000004310"]
    assert out["period_end"].to_list() == ["2026-03-31"]


def test_nports_own_ticker_is_the_fallback():
    out = holdings_frame(*_tables([_holding(HOLDING_ID="H2", ISSUER_CUSIP="999999999")]),
                         {"037833100": "AAPL"})
    assert out["holding_ticker"].to_list() == ["ZZZZ"]


def test_an_unresolvable_holding_keeps_its_cusip_and_a_blank_ticker():
    out = holdings_frame(*_tables([_holding(HOLDING_ID="H1", ISSUER_CUSIP="888888888")]), {})
    assert out["holding_ticker"].to_list() == [""]
    assert out["holding_cusip"].to_list() == ["888888888"]


def test_only_equity_positions_are_kept():
    """A fund's bonds and derivatives are real but answer a different question,
    and mixing them makes the weights unreadable."""
    rows = [_holding(), _holding(ASSET_CAT="DBT", ISSUER_CUSIP="111111111"),
            _holding(ASSET_CAT="DFE", ISSUER_CUSIP="222222222"),
            _holding(ASSET_CAT="OTHER", OTHER_ASSET="Other-Promissory Note", ISSUER_CUSIP="333333333")]
    out = holdings_frame(*_tables(rows), {"037833100": "AAPL"})
    assert len(out) == 1


def _private(name, title, value, cat="EP", **kw):
    return _holding(ISSUER_NAME=name, ISSUER_TITLE=title, ISSUER_CUSIP="N/A", BALANCE="10",
                    CURRENCY_VALUE=str(value), PERCENTAGE=str(value / 1e6), ASSET_CAT=cat,
                    FAIR_VALUE_LEVEL="3", IS_RESTRICTED_SECURITY="Y", INVESTMENT_COUNTRY="US", **kw)


def test_private_positions_without_a_cusip_stay_separate():
    """Robinhood Ventures Fund I files every private holding with CUSIP "N/A".
    Keyed on that, Databricks, Mercor and Revolut collapsed into one row."""
    rows = [
        _private("Databricks, Inc. (Series L Preferred Stock)", "Databricks, Inc. (Series L Preferred Stock)", 50_000),
        _private("Databricks, Inc. (Series K Preferred Stock)", "Databricks, Inc. (Series K Preferred Stock)", 31_666),
        _private("Revolut Group Holdings Ltd (Ordinary Shares)", "Revolut Group Holdings Ltd (Ordinary Shares)", 50_248, cat="EC"),
    ]
    out = holdings_frame(*_tables(rows), {})
    assert out.height == 3
    assert all(c.startswith("~") and len(c) == 9 for c in out["holding_cusip"].to_list())
    assert set(out["fair_value_level"].to_list()) == {"3"}
    assert set(out["restricted"].to_list()) == {1}
    assert sorted(out["asset_cat"].to_list()) == ["EC", "EP", "EP"]


def test_a_private_id_is_stable_across_runs():
    """ReplacingMergeTree replaces a row by key, so the key must not change
    between ingests, or every re-run would add a duplicate."""
    assert nport.private_id("Oura Inc. (Series E Preferred Stock)") == nport.private_id(" oura inc. (series e preferred stock) ")
    assert nport.private_id("A") != nport.private_id("B")


def test_portfolio_companies_filed_as_other_are_kept():
    """The Fundrise Innovation Fund files every private holding as OTHER /
    "Other-Portfolio Company", including the vehicles it holds them through."""
    rows = [_private("Epic Games, Inc.", "Epic Games, Inc.", 19_179, cat="OTHER", OTHER_ASSET="Other-Portfolio Company")]
    out = holdings_frame(*_tables(rows), {})
    assert out["issuer"].to_list() == ["Epic Games, Inc."]
    assert out["asset_cat"].to_list() == ["OTHER"]


def test_special_purpose_vehicles_are_kept_and_private_funds_are_not():
    """Destiny Tech100 holds SpaceX through vehicles it files as "Special
    Purpose Vehicle"; a fund-of-funds' "Private Fund" stakes are not companies."""
    rows = [
        _private("DXYZ SpaceX I LLC", "DXYZ SpaceX I LLC (economic exposure to Space Exploration Technologies Corp.)",
                 71_499, cat="OTHER", OTHER_ASSET="Special Purpose Vehicle"),
        _private("Some LP", "Some LP", 5_000, cat="OTHER", OTHER_ASSET="Private Fund"),
    ]
    out = holdings_frame(*_tables(rows), {})
    assert out["issuer"].to_list() == ["DXYZ SpaceX I LLC"]


def test_a_funds_cash_is_kept_and_tagged():
    """A newly listed venture fund held half its assets in a money-market fund.
    Servers leave it out of holdings lists but report it as cash."""
    rows = [_holding(ISSUER_NAME="First American Government Obligations Fund", ISSUER_CUSIP="31846V336",
                     ASSET_CAT="STIV")]
    out = holdings_frame(*_tables(rows), {})
    assert out["asset_cat"].to_list() == [nport.CASH_CAT]


def test_repeated_lines_for_one_security_are_summed():
    """A fund can report an issuer on several lines — different lots or
    sub-advisers — and the position is their sum."""
    rows = [_holding(BALANCE="100", CURRENCY_VALUE="1000", PERCENTAGE="1.0"),
            _holding(BALANCE="250", CURRENCY_VALUE="2500", PERCENTAGE="2.5")]
    out = holdings_frame(*_tables(rows), {"037833100": "AAPL"})
    assert len(out) == 1
    assert out["shares"].to_list() == [350.0]
    assert out["value"].to_list() == [3500.0]
    assert out["pct"].to_list() == [3.5]


def test_a_filing_without_a_readable_period_is_dropped():
    out = holdings_frame(*_tables([_holding(ACCESSION_NUMBER="A2")]), {"037833100": "AAPL"})
    assert len(out) == 0


def test_a_zero_balance_is_not_a_holding():
    out = holdings_frame(*_tables([_holding(BALANCE="0")]), {"037833100": "AAPL"})
    assert len(out) == 0


# --- serving ---------------------------------------------------------------

def test_holdings_are_looked_up_by_share_class_ticker():
    sql, params = queries.etf_holdings("ivv", limit=10)
    assert "SELECT series_id FROM fund_tickers WHERE ticker = {symbol:String}" in sql
    assert "ORDER BY h.value DESC" in sql
    assert params == {"symbol": "IVV", "lim": 10}


def test_only_each_funds_own_latest_period_is_served():
    """Funds file monthly on different cycles, so 'latest' is per fund."""
    for sql, _ in (queries.etf_holdings("IVV"), queries.etf_exposure("AAPL")):
        assert "GROUP BY fund_series_id" in sql
        assert "max(period_end)" in sql


def test_exposure_names_a_fund_by_its_exchange_traded_class():
    """VTI and VITSX are the same portfolio; VTI is the useful label."""
    sql, _ = queries.etf_exposure("AAPL")
    assert "NOT endsWith(ticker, 'X')" in sql
    assert "argMin(ticker" in sql


def test_exposure_ranks_the_stock_the_way_the_fund_page_lists_it():
    """"#1 holding" must agree with the fund's own holdings list, so the rank is
    counted over the same lines: no cash, no placeholder CUSIPs."""
    sql, _ = queries.etf_exposure("NVDA")
    assert "uniqExactIf(h.holding_cusip, h.pct > p.pct) + 1 AS rank" in sql
    assert "h.asset_cat != 'STIV'" in sql
    assert "NOT startsWith(h.holding_cusip, 'N/A')" in sql


def test_exposure_carries_the_funds_size_at_the_same_period():
    sql, _ = queries.etf_exposure("NVDA")
    assert "fund_filings FINAL" in sql
    assert "a.period_end = t.pe" in sql


def test_fund_type_follows_the_symbol_master_rule():
    assert queries.fund_type("FXAIX") == "Fund"
    assert queries.fund_type("VTI") == "ETF"
    # Four letters ending in X is an ETF (SOXX), not a mutual-fund class.
    assert queries.fund_type("SOXX") == "ETF"
    assert queries.fund_type("QCGRFX") == "Fund"


def test_holdings_are_dated_by_when_they_were_valued():
    """REPORT_ENDING_PERIOD is the fund's fiscal period end and is routinely
    after the filing date — a April 2026 filing carries 30-NOV-2026. Only
    REPORT_DATE says when the positions were worth what they say."""
    out = holdings_frame(*_tables([_holding()]), {"037833100": "AAPL"})
    assert out["period_end"].to_list() == ["2026-03-31"], "REPORT_DATE, not the fiscal period"


# ── Funds with no series id (unit investment trusts) ─────────────────────────
#
# SPY is one. Its FUND_REPORTED_INFO carries SERIES_NAME "N/A" and a blank
# SERIES_ID, so keying funds on the series dropped the largest ETF there is.

def _frames(fund_rows, registrant_rows=None):
    import polars as pl

    submission = pl.LazyFrame({"ACCESSION_NUMBER": ["A1"], "REPORT_DATE": ["31-MAR-2026"]})
    fund_info = pl.LazyFrame(fund_rows)
    holdings = pl.LazyFrame({
        "ACCESSION_NUMBER": ["A1"], "HOLDING_ID": ["H1"], "ISSUER_NAME": ["Apple Inc"],
        "ISSUER_CUSIP": ["037833100"], "BALANCE": ["100"], "CURRENCY_VALUE": ["1000"],
        "PERCENTAGE": ["7.5"], "ASSET_CAT": [nport.EQUITY_CAT],
    })
    identifiers = pl.LazyFrame({"HOLDING_ID": ["H1"], "IDENTIFIER_TICKER": ["AAPL"]})
    registrant = pl.LazyFrame(registrant_rows) if registrant_rows else None
    return nport.holdings_frame(submission, fund_info, holdings, identifiers,
                                registrant=registrant)


def test_a_trust_without_a_series_id_is_kept_and_keyed_on_its_cik():
    df = _frames(
        {"ACCESSION_NUMBER": ["A1"], "SERIES_ID": [""], "SERIES_NAME": ["N/A"]},
        {"ACCESSION_NUMBER": ["A1"], "CIK": ["0000884394"],
         "REGISTRANT_NAME": ["State Street SPDR S&P 500 ETF Trust"]},
    ).collect()
    assert df["fund_series_id"].to_list() == ["CIK0000884394"]
    # "N/A" is not a fund name; the registrant's own name is the one it has.
    assert df["fund_name"].to_list() == ["State Street SPDR S&P 500 ETF Trust"]


def test_a_fund_with_a_series_id_still_uses_it():
    df = _frames(
        {"ACCESSION_NUMBER": ["A1"], "SERIES_ID": ["S000101292"], "SERIES_NAME": ["Invesco QQQ Trust"]},
        {"ACCESSION_NUMBER": ["A1"], "CIK": ["0001067839"], "REGISTRANT_NAME": ["Invesco QQQ Trust"]},
    ).collect()
    assert df["fund_series_id"].to_list() == ["S000101292"]


def test_a_filing_with_neither_a_series_nor_a_cik_is_still_dropped():
    df = _frames(
        {"ACCESSION_NUMBER": ["A1"], "SERIES_ID": [""], "SERIES_NAME": ["N/A"]},
        {"ACCESSION_NUMBER": ["A1"], "CIK": [""], "REGISTRANT_NAME": [""]},
    ).collect()
    assert df.height == 0


def test_trust_tickers_take_only_the_ciks_that_filed_as_trusts():
    payload = json.dumps({
        "0": {"cik_str": 884394, "ticker": "SPY", "title": "SPDR S&P 500 ETF TRUST"},
        "1": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
    })
    rows = nport.parse_trust_tickers(payload, {"0000884394"})
    assert rows == [{"ticker": "SPY", "series_id": "CIK0000884394", "class_id": "", "cik": 884394}]


def test_net_assets_are_kept_per_fund_and_period():
    """A closed-end fund's NAV per share is net assets over shares; N-PORT
    carries the net assets of every period it files."""
    submission = pl.DataFrame([{"ACCESSION_NUMBER": "A1", "REPORT_DATE": "30-JUN-2026"}])
    fund_info = pl.DataFrame([{"ACCESSION_NUMBER": "A1", "SERIES_ID": "", "SERIES_NAME": "N/A",
                               "NET_ASSETS": "681768890.13", "TOTAL_ASSETS": "686489558.83"}])
    registrant = pl.DataFrame([{"ACCESSION_NUMBER": "A1", "CIK": "0002085091",
                                "REGISTRANT_NAME": "Robinhood Ventures Fund I"}])
    out = nport.filings_frame(submission, fund_info, registrant)
    assert out.to_dicts() == [{"fund_series_id": "CIK0002085091", "fund_name": "Robinhood Ventures Fund I",
                               "period_end": "2026-06-30", "net_assets": 681768890.13,
                               "total_assets": 686489558.83}]


def _twice(second: dict, series=("S1", "S1"), names=("Monetta Fund", "Monetta Fund"),
           second_cusip="037833100"):
    base = {"FILING_DATE": "25-AUG-2026", "SUB_TYPE": "NPORT-P", "REPORT_DATE": "30-JUN-2026",
            "REPORT_ENDING_PERIOD": "31-DEC-2026"}
    sub = pl.DataFrame([{"ACCESSION_NUMBER": "A1", **base}, {"ACCESSION_NUMBER": "A2", **base, **second}])
    info = pl.DataFrame([{"ACCESSION_NUMBER": a, "SERIES_ID": s, "SERIES_NAME": n, "NET_ASSETS": v}
                         for a, s, n, v in zip(("A1", "A2"), series, names, ("100", "109"), strict=True)])
    reg = pl.DataFrame([{"ACCESSION_NUMBER": a, "CIK": "77", "REGISTRANT_NAME": "Trust"} for a in ("A1", "A2")])
    ids = pl.DataFrame([{"HOLDING_ID": "H1", "IDENTIFIER_TICKER": ""}])
    held = pl.DataFrame([_holding(BALANCE="22000"), _holding(ACCESSION_NUMBER="A2", BALANCE="23000",
                                                               ISSUER_CUSIP=second_cusip)])
    return holdings_frame(sub, info, held, ids, {}, reg), nport.filings_frame(sub, info, reg)


@pytest.mark.parametrize("second", [
    {"FILING_DATE": "27-AUG-2026"}, {"SUB_TYPE": "NPORT-P/A"}])
def test_a_fund_that_files_twice_for_a_period_is_counted_once(second):
    """The Monetta Fund was served 199.9% invested: a report and its second
    filing were summed."""
    held, filings = _twice(second)
    assert held["shares"].to_list() == [23000.0] and filings["net_assets"].to_list() == [109.0]


def test_portfolios_under_one_cik_without_a_series_are_not_each_others_amendments():
    held, _ = _twice({"FILING_DATE": "27-AUG-2026"}, series=("", ""), names=("Fund A", "Fund B"))
    assert held["shares"].to_list() == [45000.0]


def test_a_portfolio_split_over_two_reports_is_kept_whole():
    """Stone Ridge's lending fund files its 200,000 loans in parts."""
    held, filings = _twice({"FILING_DATE": "27-AUG-2026"}, second_cusip="594918104")
    assert sorted(held["shares"].to_list()) == [22000.0, 23000.0]
    assert filings.height == 1


def test_a_fund_that_files_twice_is_read_from_a_lazy_scan(monkeypatch):
    """`ingest` scans the archive lazily. Every test passed loaded frames, and
    the job failed on 27 December 2026: 'LazyFrame' has no attribute 'height'."""
    def lazy(sub, info, held, ids, tickers, reg):
        out = nport.holdings_frame(*(f.lazy() for f in (sub, info, held, ids)), tickers, reg.lazy())
        return out.lazy().collect()

    monkeypatch.setitem(globals(), "holdings_frame", lazy)
    held, _ = _twice({"FILING_DATE": "27-AUG-2026"})
    assert held["shares"].to_list() == [23000.0]
