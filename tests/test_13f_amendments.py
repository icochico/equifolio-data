"""13F amendments and tables that are not the filer's own.

On 14 August 2026 Sixth Street Partners' 13F-HR declared 9 positions worth
$579M on its cover and carried Charles Schwab Investment Management's
3,438-row, $751bn table; a RESTATEMENT the same day carried its own 9. Both
were kept, so Schwab's book was counted twice across 3,438 stocks.
"""
import polars as pl

from src.ingest.submission import cover_summary
from src.ingest.thirteenf import resolve_amendments, table_matches_cover
from src.ingest.thirteenf_bulk import standing_accessions


def f(acc, filed, amendment="", cik=1, period="2026-06-30"):
    return {"cik": cik, "period_end": period, "filed": filed, "accession": acc,
            "amendment": amendment}


def kept(fs):
    return [x["accession"] for x in resolve_amendments(fs)[0]]


def test_a_restatement_replaces_the_report_it_restates():
    fs = [f("a", "2026-08-14"), f("b", "2026-08-14", "RESTATEMENT")]
    assert kept(fs) == ["b"]
    assert resolve_amendments(fs)[1] == [(1, "2026-06-30")]


def test_new_holdings_add_to_what_stands():
    fs = [f("a", "2026-08-10"), f("b", "2026-08-20", "NEW HOLDINGS")]
    assert kept(fs) == ["a", "b"]
    assert resolve_amendments(fs)[1] == []


def test_a_restatement_also_replaces_earlier_additions():
    fs = [f("a", "2026-08-10"), f("b", "2026-08-12", "NEW HOLDINGS"),
          f("c", "2026-09-01", "RESTATEMENT"), f("d", "2026-09-05", "NEW HOLDINGS")]
    assert kept(fs) == ["c", "d"]


def test_managers_and_quarters_are_resolved_apart():
    fs = [f("a", "2026-08-14", cik=1), f("b", "2026-08-14", "RESTATEMENT", cik=2),
          f("c", "2026-05-14", cik=1, period="2026-03-31")]
    assert sorted(kept(fs)) == ["a", "b", "c"]


def test_a_table_far_beyond_its_cover_is_someone_elses():
    assert not table_matches_cover(3438, 751e9, {"entries": 9, "value": 579e6})
    # A sloppy cover the other way round, or a blank one, is not evidence.
    assert table_matches_cover(372, 1e9, {"entries": 945089, "value": 1e9})
    assert table_matches_cover(161, 1e8, {"entries": 0, "value": 1e8})
    # Entries alone are not enough.
    assert table_matches_cover(3636, 2e9, {"entries": 682, "value": 1.9e9})


def test_the_cover_page_is_read_from_the_submission():
    txt = ("<edgarSubmission><headerData><submissionType>13F-HR/A</submissionType></headerData>"
           "<formData><coverPage><isAmendment>true</isAmendment><amendmentInfo>"
           "<amendmentType>RESTATEMENT</amendmentType></amendmentInfo></coverPage>"
           "<summaryPage><tableEntryTotal>9</tableEntryTotal>"
           "<tableValueTotal>579182557</tableValueTotal></summaryPage></formData></edgarSubmission>")
    assert cover_summary(txt) == {"amendment": "RESTATEMENT", "entries": 9.0, "value": 579182557.0}
    assert cover_summary(txt.replace("true", "false"))["amendment"] == ""


def test_a_bulk_window_keeps_only_the_standing_filings():
    s = lambda **c: pl.DataFrame({k: [str(x) for x in v] for k, v in c.items()})  # noqa: E731
    submission = s(ACCESSION_NUMBER=["orig", "rest", "other"], FILING_DATE=["14-AUG-2026"] * 3,
                   SUBMISSIONTYPE=["13F-HR", "13F-HR/A", "13F-HR"], CIK=[1812095, 1812095, 2],
                   PERIODOFREPORT=["30-JUN-2026"] * 3)
    coverpage = s(ACCESSION_NUMBER=["orig", "rest", "other"], FILINGMANAGER_NAME=["SS", "SS", "X"],
                  ISAMENDMENT=["N", "Y", "N"], AMENDMENTTYPE=["", "RESTATEMENT", ""])
    summary = s(ACCESSION_NUMBER=["orig", "rest", "other"], TABLEENTRYTOTAL=[9, 9, 1],
                TABLEVALUETOTAL=[579e6, 579e6, 10])
    infotable = s(ACCESSION_NUMBER=["orig"] * 40 + ["rest"] * 9 + ["other"],
                  VALUE=[50e9] * 40 + [64e6] * 9 + [10])
    assert standing_accessions(submission, coverpage, summary, infotable) == {"rest", "other"}
