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
            _holding(ASSET_CAT="DFE", ISSUER_CUSIP="222222222")]
    out = holdings_frame(*_tables(rows), {"037833100": "AAPL"})
    assert len(out) == 1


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
    assert "argMin(f.ticker" in sql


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
