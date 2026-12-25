"""13F holdings from SEC's quarterly bulk data sets."""
from __future__ import annotations

import datetime

import pytest

from src.ingest.thirteenf_bulk import parse_sec_date, recent_quarters, window_name

pl = pytest.importorskip("polars")

from src.ingest.thirteenf_bulk import holdings_frame, options_frame  # noqa: E402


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


# --- option positions --------------------------------------------------------

def test_options_are_kept_apart_from_holdings():
    """Both frames read the same INFOTABLE and must partition it: a row belongs
    to exactly one of them, so no position is lost and none is double counted."""
    tables = _tables([_info(), _info(PUTCALL="Put", SSHPRNAMT="900")])
    held = holdings_frame(*tables, {"037833100": "AAPL"})
    opts = options_frame(*tables, {"037833100": "AAPL"})
    assert held["shares"].to_list() == [100.0]
    assert opts["shares"].to_list() == [900.0]
    assert opts["put_call"].to_list() == ["Put"]


def test_a_put_and_a_call_on_one_issuer_stay_two_positions():
    """The hazard the separate table exists for. Grouping without put_call
    would sum a bearish and a bullish bet into one meaningless number, and
    institutional_holdings' sort key cannot carry put_call without rebuilding
    25.5M rows — so a ReplacingMergeTree there would keep whichever merged last."""
    opts = options_frame(*_tables([
        _info(PUTCALL="Put", SSHPRNAMT="900", VALUE="90"),
        _info(PUTCALL="Call", SSHPRNAMT="400", VALUE="40"),
    ]), {"037833100": "AAPL"})
    assert len(opts) == 2
    assert sorted(opts["put_call"].to_list()) == ["Call", "Put"]
    by = dict(zip(opts["put_call"].to_list(), opts["shares"].to_list()))
    assert by["Put"] == 900.0 and by["Call"] == 400.0


def test_the_filed_casing_is_normalised():
    """Some windows file PUT, others Put. Two spellings are not two positions,
    and they would sort as two rows under the put_call sort key."""
    opts = options_frame(*_tables([_info(PUTCALL="PUT", SSHPRNAMT="900")]),
                         {"037833100": "AAPL"})
    assert opts["put_call"].to_list() == ["Put"]


def test_a_principal_amount_option_is_still_excluded():
    """PRN is a dollar face value whichever column it sits beside."""
    opts = options_frame(*_tables([
        _info(PUTCALL="Put", SSHPRNAMT="900", SSHPRNAMTTYPE="PRN"),
    ]), {"037833100": "AAPL"})
    assert len(opts) == 0


def test_the_discretion_split_collapses_within_one_side():
    opts = options_frame(*_tables([
        _info(PUTCALL="Put", SSHPRNAMT="900", VALUE="90"),
        _info(PUTCALL="Put", SSHPRNAMT="100", VALUE="10"),
    ]), {"037833100": "AAPL"})
    assert len(opts) == 1
    assert opts["shares"].to_list() == [1000.0]
    assert opts["value"].to_list() == [100.0]


def test_a_filing_with_shares_and_value_transposed_is_put_back():
    """CalSTRS's 13F for June 2026 swapped the two columns in every row: 6.4
    billion Apple shares worth $22M. Every symbol it holds gained phantom
    shares (Viavi: 12.8M against a true 0.27M). Measured against what the
    other filers' rows imply for the same security, the filing's prices are
    off by orders of magnitude and the swapped reading is the market's."""
    submission = pl.DataFrame([
        {"ACCESSION_NUMBER": a, "FILING_DATE": "14-AUG-2026", "SUBMISSIONTYPE": "13F-HR",
         "CIK": c, "PERIODOFREPORT": "30-JUN-2026"}
        for a, c in (("OK1", "1"), ("OK2", "2"), ("BAD", "3"))])
    coverpage = pl.DataFrame([{"ACCESSION_NUMBER": a, "FILINGMANAGER_NAME": a}
                              for a in ("OK1", "OK2", "BAD")])
    def row(acc, cusip, shares, value):
        return _info(ACCESSION_NUMBER=acc, CUSIP=cusip, SSHPRNAMT=shares, VALUE=value)
    info = pl.DataFrame([
        row("OK1", "037833100", 1000, 289_000), row("OK2", "037833100", 4000, 1_156_000),
        row("OK1", "925550105", 500, 23_000), row("OK2", "925550105", 800, 37_000),
        # As filed: the share column holds the dollar value and vice versa.
        row("BAD", "037833100", 6_446_426_607, 22_278_223),
        row("BAD", "925550105", 12_773_316, 267_504),
    ])
    out = {(r["holder_cik"], r["cusip"]): (r["shares"], r["value"])
           for r in holdings_frame(submission, coverpage, info, {}).to_dicts()}
    assert out[(3, "037833100")] == (22_278_223, 6_446_426_607)
    assert out[(3, "925550105")] == (267_504, 12_773_316)
    assert out[(1, "037833100")] == (1000, 289_000), "ordinary filings are untouched"


def test_one_odd_price_does_not_swap_a_filing():
    submission = pl.DataFrame([
        {"ACCESSION_NUMBER": a, "FILING_DATE": "14-AUG-2026", "SUBMISSIONTYPE": "13F-HR",
         "CIK": c, "PERIODOFREPORT": "30-JUN-2026"} for a, c in (("OK1", "1"), ("F", "3"))])
    coverpage = pl.DataFrame([{"ACCESSION_NUMBER": a, "FILINGMANAGER_NAME": a} for a in ("OK1", "F")])
    def row(acc, cusip, shares, value):
        return _info(ACCESSION_NUMBER=acc, CUSIP=cusip, SSHPRNAMT=shares, VALUE=value)
    info = pl.DataFrame([
        row("OK1", "037833100", 1000, 250_000), row("OK1", "925550105", 500, 23_000),
        row("OK1", "594918104", 100, 50_000),
        row("F", "037833100", 2000, 500_000), row("F", "925550105", 1000, 46_000),
        row("F", "594918104", 1_000_000, 500),   # one bad row, the rest fine
    ])
    out = {(r["holder_cik"], r["cusip"]): r["shares"]
           for r in holdings_frame(submission, coverpage, info, {}).to_dicts()}
    assert out[(3, "037833100")] == 2000


def test_a_filing_in_thousands_of_dollars_is_scaled_to_dollars():
    """T. Rowe Price still files value in thousands; the SEC has required
    dollars since 2023."""
    submission = pl.DataFrame([
        {"ACCESSION_NUMBER": a, "FILING_DATE": "14-AUG-2026", "SUBMISSIONTYPE": "13F-HR",
         "CIK": c, "PERIODOFREPORT": "30-JUN-2026"}
        for a, c in (("OK1", "1"), ("OK2", "2"), ("K", "3"))])
    coverpage = pl.DataFrame([{"ACCESSION_NUMBER": a, "FILINGMANAGER_NAME": a}
                              for a in ("OK1", "OK2", "K")])
    def row(acc, cusip, shares, value):
        return _info(ACCESSION_NUMBER=acc, CUSIP=cusip, SSHPRNAMT=shares, VALUE=value)
    info = pl.DataFrame([
        row("OK1", "037833100", 1000, 289_000), row("OK2", "037833100", 4000, 1_156_000),
        row("OK1", "925550105", 500, 23_000), row("OK2", "925550105", 800, 37_000),
        row("K", "037833100", 10_000, 2_890), row("K", "925550105", 2_000, 92),
    ])
    out = {(r["holder_cik"], r["cusip"]): (r["shares"], r["value"])
           for r in holdings_frame(submission, coverpage, info, {}).to_dicts()}
    assert out[(3, "037833100")] == (10_000, 2_890_000)
    assert out[(3, "925550105")] == (2_000, 92_000)


def test_a_window_is_looked_for_where_the_sec_puts_new_ones(monkeypatch, tmp_path):
    from datetime import date

    from src.ingest import thirteenf_bulk as t

    new, old = t.window_name(2026, 2), t.window_name(2026, 1)
    there = {f"{t.NEW_BASE}/{new}", f"{t.BASE}/{old}"}
    monkeypatch.setattr(t, "_download", lambda url: b"zip" if url in there else None)
    s = t.ThirteenFBulkScraper([(2026, 3), (2026, 2), (2026, 1)], data_dir=tmp_path)
    d = s.fetch("2026-12-25")
    assert sorted(f.name for f in d.iterdir()) == sorted([new, old]) and s.missing == [(2026, 3)]
    assert t.window_end(2026, 2) == date(2026, 8, 31) and t.window_end(2025, 4) == date(2026, 2, 28)
