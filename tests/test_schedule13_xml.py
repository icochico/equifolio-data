"""SCHEDULE 13D/13G structured XML (the SEC's format since December 2024).

Fixtures are real filings from the 2026-09-16 EDGAR daily index.
"""
from __future__ import annotations

from pathlib import Path

from src.ingest.activist import (SCHEDULE_FORMS, common_ticker, parse_schedule13_xml,
                                 schedule13_xml)

FIX = Path(__file__).parent / "fixtures" / "schedule13"


def _xml(name: str) -> str:
    return (FIX / f"{name}.xml").read_text()


def test_13g_reads_the_cover_page_and_resolves_by_cusip():
    (row,) = parse_schedule13_xml(_xml("SCHEDULE_13G"), cusip_map={"758075402": "RWT"})
    assert row == {"symbol": "RWT", "filer_name": "Bay Pond Partners, L.P.",
                   "filing_type": "13G", "pct_of_class": 5.7, "shares": 7151539.0,
                   "event_date": "2026-09-10"}


def test_13d_takes_the_largest_reporting_person():
    (row,) = parse_schedule13_xml(_xml("SCHEDULE_13D"), cusip_map={"312084106": "SWD"})
    assert (row["filing_type"], row["pct_of_class"], row["event_date"]) == ("13D", 17.2, "2026-09-09")
    # Three group members report 17.2%; the first-listed, the filing's lead, is
    # named, not whichever member's count is a few shares higher.
    assert row["shares"] == 36337333.0 and row["filer_name"] == "Charles Robert Abele"


def test_13d_amendment_is_a_13d():
    (row,) = parse_schedule13_xml(_xml("SCHEDULE_13D-A"), cusip_map={"07725L102": "ONC"})
    assert (row["symbol"], row["filing_type"], row["pct_of_class"]) == ("ONC", "13D", 7.8)
    assert row["filer_name"] == "Baker Bros. Advisors LP"


def test_item4_free_text_percent_is_not_read():
    # The 13G/A's Item 4 says "20%"; the cover page says 20.0. Same answer, but
    # only the structured field is parsed.
    (row,) = parse_schedule13_xml(_xml("SCHEDULE_13G-A"), cusip_map={})
    assert row["pct_of_class"] == 20.0


def test_a_preferred_series_is_not_booked_to_the_common_stock():
    # Ares's filing is against preferred CUSIPs (04014F4*0 ...), not the common;
    # the issuer-CIK fallback must not turn it into a stake in the ticker.
    (row,) = parse_schedule13_xml(_xml("SCHEDULE_13G-A"), cusip_map={},
                                  cik_tickers={"1515324": ["ARDC"]})
    assert row["symbol"] == ""


def test_common_shares_fall_back_to_a_single_issuer_ticker():
    (row,) = parse_schedule13_xml(_xml("SCHEDULE_13G"), cusip_map={},
                                  cik_tickers={"930236": ["RWT", "RWT-PA"]})
    assert row["symbol"] == "RWT"


def test_common_ticker_drops_derivatives_but_not_classes():
    assert common_ticker(["ASML", "ASMLF"]) == "ASML"
    assert common_ticker(["ABCD", "ABCDW", "ABCDU"]) == "ABCD"
    assert common_ticker(["ORCL", "ORCL-PD"]) == "ORCL"
    assert common_ticker(["GOOGL", "GOOG", "GOOGM", "GOOGN"]) == ""
    assert common_ticker(["BRK-B", "BRK-A"]) == ""


def test_xml_is_found_inside_the_full_submission():
    sub = ("<SEC-DOCUMENT>\n<DOCUMENT>\n<TYPE>SCHEDULE 13G\n<TEXT>\n<XML>\n"
           + _xml("SCHEDULE_13G") + "\n</XML>\n</TEXT>\n</DOCUMENT>")
    assert schedule13_xml(sub).lstrip().startswith("<?xml")
    assert schedule13_xml("<XML><ownershipDocument/></XML>") is None


def test_malformed_xml_is_no_row_not_an_error():
    assert parse_schedule13_xml("<edgarSubmission><unclosed>", cusip_map={}) == []


def test_new_and_old_form_names_are_both_ingested():
    assert {"SCHEDULE 13D", "SCHEDULE 13G/A", "SC 13D", "SC 13G/A"} <= SCHEDULE_FORMS


def test_a_placeholder_cusip_does_not_resolve():
    xml = _xml("SCHEDULE_13G").replace("758075402", "000000000")
    (row,) = parse_schedule13_xml(xml, cusip_map={"000000000": "NA"})
    assert row["symbol"] == ""


def test_parallel_ingest_dedupes_and_keeps_every_filing(tmp_path, monkeypatch):
    """Threads must not drop or double a filing; the index's duplicate listing
    (subject and filer) is fetched once."""
    import threading

    import polars as pl

    from src.ingest import activist

    xml = _xml("SCHEDULE_13G")
    fetched, lock = [], threading.Lock()

    def fake_submission(cik, acc):
        with lock:
            fetched.append(acc)
        return f"<XML>\n{xml.replace('758075402', '037833100')}\n</XML>"

    monkeypatch.setattr(activist.sec, "full_submission", fake_submission)
    filings = [{"cik": "1", "accession": f"0000000000-26-{i:06d}", "form": "SCHEDULE 13G",
                "filed": "2026-09-16"} for i in range(40)]
    filings += filings[:10]                                  # listed twice in the index
    n = activist.ingest_activist_filings(filings, cusip_map={"037833100": "AAPL"},
                                         as_of="t", data_dir=tmp_path, workers=8)
    assert n == 40 and sorted(fetched) == sorted({f["accession"] for f in filings})
    df = pl.read_parquet(tmp_path / "silver" / "activist_positions" / "dt=t" / "*.parquet")
    assert df["symbol"].to_list() == ["AAPL"] * 40


def test_two_polls_on_one_day_both_keep_their_rows(tmp_path, monkeypatch):
    """The real-time poller writes the day's partition every five minutes; a
    fixed part-data.parquet let each poll erase the one before from silver,
    and a poll whose fetches all failed wrote an empty file over it."""
    import polars as pl

    from src.ingest import activist

    xml = _xml("SCHEDULE_13G")
    monkeypatch.setattr(activist.sec, "full_submission",
                        lambda cik, acc: f"<XML>\n{xml.replace('758075402', '037833100')}\n</XML>")
    for i in range(2):
        activist.ingest_activist_filings(
            [{"cik": "1", "accession": f"0000000000-26-00000{i}", "form": "SCHEDULE 13G",
              "filed": "2026-09-16"}], cusip_map={"037833100": "AAPL"}, as_of="t",
            data_dir=tmp_path, workers=1)

    def failing(cik, acc):
        raise OSError("down")
    monkeypatch.setattr(activist.sec, "full_submission", failing)
    activist.ingest_activist_filings(
        [{"cik": "1", "accession": "0000000000-26-000009", "form": "SCHEDULE 13G",
          "filed": "2026-09-16"}], as_of="t", data_dir=tmp_path, workers=1)
    parts = sorted((tmp_path / "silver" / "activist_positions" / "dt=t").glob("*.parquet"))
    assert len(parts) == 2, "one part per poll that read something"
    assert pl.concat([pl.read_parquet(p) for p in parts]).height == 2
