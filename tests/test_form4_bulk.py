"""Insider transactions from SEC's quarterly Form 3/4/5 data sets."""
from __future__ import annotations

import datetime

import pytest

from src.ingest.form4_bulk import (
    MAX_PLAUSIBLE_PRICE,
    PLACEHOLDER_SYMBOLS,
    quarter_name,
    recent_quarters,
)

pl = pytest.importorskip("polars")

from src.ingest.form4_bulk import transactions_frame  # noqa: E402


def test_quarter_filenames():
    assert quarter_name(2026, 1) == "2026q1_form345.zip"
    with pytest.raises(ValueError, match="quarter must be 1-4"):
        quarter_name(2026, 9)


def test_recent_quarters_skips_the_open_one():
    assert recent_quarters(2, datetime.date(2026, 9, 2)) == [(2026, 2), (2026, 1)]


def _tables(trans_rows, *, symbol="NVDA", doc="4"):
    submission = pl.DataFrame([{
        "ACCESSION_NUMBER": "A1", "FILING_DATE": "24-MAR-2026",
        "DOCUMENT_TYPE": doc, "ISSUERTRADINGSYMBOL": symbol,
    }])
    owners = pl.DataFrame([{
        "ACCESSION_NUMBER": "A1", "RPTOWNERNAME": "Kress Colette",
        "RPTOWNER_TITLE": "EVP & Chief Financial Officer",
        "RPTOWNER_RELATIONSHIP": "Officer",
    }])
    return submission, owners, pl.DataFrame(trans_rows)


def _trans(**kw):
    row = {"ACCESSION_NUMBER": "A1", "TRANS_DATE": "20-MAR-2026", "TRANS_CODE": "S",
           "TRANS_SHARES": "715", "TRANS_PRICEPERSHARE": "172.01"}
    row.update(kw)
    return row


def test_the_ticker_comes_straight_from_the_filing():
    """A Form 4 is filed about a named issuer, so unlike 13F and N-PORT no
    identifier resolution is needed."""
    out = transactions_frame(*_tables([_trans()]))
    assert out["symbol"].to_list() == ["NVDA"]
    assert out["insider_name"].to_list() == ["Kress Colette"]
    assert out["insider_role"].to_list() == ["EVP & Chief Financial Officer"]
    assert out["value"].to_list() == [715 * 172.01]


def test_shares_stay_unsigned_because_the_code_carries_direction():
    """The metric executors read sumIf(shares, code='P') against code='S';
    signing the quantity here would double-count every sale."""
    out = transactions_frame(*_tables([_trans(TRANS_SHARES="-715")]))
    assert out["shares"].to_list() == [715.0]
    assert out["code"].to_list() == ["S"]


def test_form_3_and_5_are_not_transactions():
    """Form 3 is an initial holdings statement, Form 5 an annual catch-up."""
    for doc in ("3", "5"):
        assert len(transactions_frame(*_tables([_trans()], doc=doc))) == 0
    amended = transactions_frame(*_tables([_trans()], doc="4/A"))
    assert len(amended) == 1, "an amendment restates a 4"


def test_issuers_without_a_ticker_are_dropped():
    """A private company's officers still file Section 16 reports. Left in,
    'NONE' becomes a company with over a thousand transactions."""
    for placeholder in sorted(PLACEHOLDER_SYMBOLS):
        assert len(transactions_frame(*_tables([_trans()], symbol=placeholder))) == 0


def test_a_transaction_cannot_postdate_the_filing_that_discloses_it():
    """Filings carry mistyped dates — a year of 0025, or a date in the future."""
    assert len(transactions_frame(*_tables([_trans(TRANS_DATE="19-MAR-2028")]))) == 0
    assert len(transactions_frame(*_tables([_trans(TRANS_DATE="18-JUN-0025")]))) == 0


def test_a_genuinely_late_disclosure_is_kept():
    """A 2019 transaction reported in 2026 is a real Form 5 catch-up, not a typo."""
    out = transactions_frame(*_tables([_trans(TRANS_DATE="02-SEP-2019")]))
    assert out["txn_date"].to_list() == ["2019-09-02"]


def test_an_impossible_price_is_dropped_but_the_trade_is_kept():
    """One filer entered the whole position's value in the per-share box —
    $24,035,774.40 for a stock trading at $0.24 — and outweighed every other
    company in the value ranking. The trade happened; the price is unusable."""
    out = transactions_frame(*_tables([_trans(TRANS_CODE="P", TRANS_SHARES="100149060",
                                              TRANS_PRICEPERSHARE="24035774.4")]))
    assert len(out) == 1, "the transaction is real"
    assert out["price"].to_list() == [None]
    assert out["value"].to_list() == [None], "no value without a price"
    assert out["shares"].to_list() == [100149060.0], "the share count is still usable"


def test_the_most_expensive_real_listing_survives():
    """Berkshire's A shares are a few hundred thousand dollars, so the bound has
    a wide margin over anything genuine."""
    out = transactions_frame(*_tables([_trans(TRANS_PRICEPERSHARE="569291.46")]))
    assert out["price"].to_list() == [569291.46]
    assert MAX_PLAUSIBLE_PRICE > 569291.46


def test_a_zero_share_line_is_not_a_transaction():
    assert len(transactions_frame(*_tables([_trans(TRANS_SHARES="0")]))) == 0


def test_bulk_keeps_ownership_and_accession():
    """The data set's DIRECT_INDIRECT_OWNERSHIP column and the accession reach
    silver, so a direct and an indirect trade of the same size stay apart."""
    out = transactions_frame(*_tables([
        _trans(TRANS_SHARES="18072", TRANS_PRICEPERSHARE="83", DIRECT_INDIRECT_OWNERSHIP="D"),
        _trans(TRANS_SHARES="18072", TRANS_PRICEPERSHARE="83", DIRECT_INDIRECT_OWNERSHIP="I"),
    ]))
    assert out["ownership"].to_list() == ["D", "I"]
    assert out["accession"].to_list() == ["A1", "A1"]


def test_bulk_without_the_ownership_column_leaves_it_blank():
    out = transactions_frame(*_tables([_trans()]))
    assert out["ownership"].to_list() == [""]


def test_a_data_set_without_the_ownership_column_is_logged(caplog):
    with caplog.at_level("WARNING"):
        transactions_frame(*_tables([_trans()]))
    assert "DIRECT_INDIRECT_OWNERSHIP" in caplog.text
