"""13F holdings from SEC's quarterly bulk data sets."""
from __future__ import annotations

import datetime

import pytest

from src.ingest.thirteenf_bulk import parse_sec_date, recent_quarters, window_name

pl = pytest.importorskip("polars")

from src.ingest.thirteenf_bulk import holdings_frame  # noqa: E402


def test_window_names_match_the_sec_filing_window():
    """A quarter's filings arrive in the three months after it ends."""
    assert window_name(2026, 1) == "01mar2026-31may2026_form13f.zip"
    assert window_name(2026, 2) == "01jun2026-31aug2026_form13f.zip"
    assert window_name(2026, 3) == "01sep2026-30nov2026_form13f.zip"


def test_the_q4_window_runs_into_the_next_year():
    assert window_name(2025, 4) == "01dec2025-28feb2026_form13f.zip"


def test_an_invalid_quarter_is_refused():
    with pytest.raises(ValueError, match="quarter must be 1-4"):
        window_name(2026, 5)


def test_sec_dates_become_iso():
    assert parse_sec_date("31-MAR-2026") == "2026-03-31"
    assert parse_sec_date("1-JAN-2026") == "2026-01-01"


def test_an_unparseable_date_is_empty_not_a_guess():
    for bad in ("", "2026-03-31", "31-XXX-2026", "garbage"):
        assert parse_sec_date(bad) == ""


def test_recent_quarters_skips_the_still_open_window():
    """On 2 Sep 2026 we are in Q3; its window closes in December."""
    assert recent_quarters(2, datetime.date(2026, 9, 2)) == [(2026, 2), (2026, 1)]
    assert recent_quarters(2, datetime.date(2026, 1, 5)) == [(2025, 4), (2025, 3)]


# --- the join ---------------------------------------------------------------

def _tables(info_rows):
    submission = pl.DataFrame([
        {"ACCESSION_NUMBER": "A1", "FILING_DATE": "14-MAY-2026",
         "SUBMISSIONTYPE": "13F-HR", "CIK": "102909", "PERIODOFREPORT": "31-MAR-2026"},
        {"ACCESSION_NUMBER": "NT", "FILING_DATE": "14-MAY-2026",
         "SUBMISSIONTYPE": "13F-NT", "CIK": "999", "PERIODOFREPORT": "31-MAR-2026"},
    ])
    coverpage = pl.DataFrame([
        {"ACCESSION_NUMBER": "A1", "FILINGMANAGER_NAME": "VANGUARD GROUP INC"},
        {"ACCESSION_NUMBER": "NT", "FILINGMANAGER_NAME": "NOTICE FILER"},
    ])
    return submission, coverpage, pl.DataFrame(info_rows)


def _info(**kw):
    row = {"ACCESSION_NUMBER": "A1", "NAMEOFISSUER": "APPLE INC", "CUSIP": "037833100",
           "VALUE": "1000", "SSHPRNAMT": "100", "SSHPRNAMTTYPE": "SH", "PUTCALL": ""}
    row.update(kw)
    return row


def test_the_holder_cik_comes_from_the_submission_not_the_accession():
    """The accession's prefix is the filing agent — often a service bureau —
    so deriving the holder from it credits positions to the wrong party."""
    out = holdings_frame(*_tables([_info()]), {"037833100": "AAPL"})
    assert out["holder_cik"].to_list() == [102909]
    assert out["holder_name"].to_list() == ["VANGUARD GROUP INC"]
    assert out["symbol"].to_list() == ["AAPL"]


def test_split_discretion_lines_are_summed_into_one_position():
    out = holdings_frame(*_tables([
        _info(VALUE="1000", SSHPRNAMT="100"),
        _info(VALUE="2500", SSHPRNAMT="250"),
    ]), {"037833100": "AAPL"})
    assert len(out) == 1
    assert out["shares"].to_list() == [350.0]
    assert out["value"].to_list() == [3500.0]


def test_option_positions_are_not_share_holdings():
    out = holdings_frame(*_tables([_info(), _info(PUTCALL="Call", SSHPRNAMT="900")]),
                         {"037833100": "AAPL"})
    assert out["shares"].to_list() == [100.0], "the call must not join the share count"


def test_principal_amounts_are_not_share_counts():
    out = holdings_frame(*_tables([_info(), _info(SSHPRNAMTTYPE="PRN", SSHPRNAMT="500")]),
                         {"037833100": "AAPL"})
    assert out["shares"].to_list() == [100.0]


def test_notice_filings_carry_no_holdings():
    """A 13F-NT reports that holdings are filed by someone else."""
    out = holdings_frame(*_tables([_info(ACCESSION_NUMBER="NT")]), {"037833100": "AAPL"})
    assert len(out) == 0


def test_an_unmapped_cusip_gets_a_blank_symbol_not_a_guess():
    out = holdings_frame(*_tables([_info(CUSIP="999999999")]), {"037833100": "AAPL"})
    assert out["symbol"].to_list() == [""]
    assert out["cusip"].to_list() == ["999999999"]


def test_malformed_rows_are_dropped():
    out = holdings_frame(*_tables([
        _info(CUSIP="SHORT"), _info(SSHPRNAMT="0"), _info(SSHPRNAMT="-5"), _info(),
    ]), {"037833100": "AAPL"})
    assert len(out) == 1 and out["shares"].to_list() == [100.0]


def test_each_quarter_is_a_separate_position():
    submission = pl.DataFrame([
        {"ACCESSION_NUMBER": "A1", "FILING_DATE": "14-MAY-2026",
         "SUBMISSIONTYPE": "13F-HR", "CIK": "102909", "PERIODOFREPORT": "31-MAR-2026"},
        {"ACCESSION_NUMBER": "A2", "FILING_DATE": "14-AUG-2026",
         "SUBMISSIONTYPE": "13F-HR", "CIK": "102909", "PERIODOFREPORT": "30-JUN-2026"},
    ])
    coverpage = pl.DataFrame([
        {"ACCESSION_NUMBER": "A1", "FILINGMANAGER_NAME": "VANGUARD GROUP INC"},
        {"ACCESSION_NUMBER": "A2", "FILINGMANAGER_NAME": "VANGUARD GROUP INC"},
    ])
    info = pl.DataFrame([_info(), _info(ACCESSION_NUMBER="A2", SSHPRNAMT="200")])
    out = holdings_frame(submission, coverpage, info, {"037833100": "AAPL"})
    assert sorted(out["period_end"].to_list()) == ["2026-03-31", "2026-06-30"]
