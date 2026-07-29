"""EDGAR daily-index parser: fixed-width rows, multi-word forms, CIK discovery."""
from __future__ import annotations

from src.ingest import daily_index

# A trimmed real-shaped form.*.idx: header block, dashed separator, then rows.
IDX = """Description:           Daily Index of EDGAR Dissemination Feed by Form Type
Last Data Received:    Jul 24, 2026
Comments:              webmaster@sec.gov

Form Type   Company Name                                                  CIK         Date Filed  File Name
---------------------------------------------------------------------------------------------------------------------------------------------
4                COOK TIMOTHY D                                                 1214156     20260724    edgar/data/1214156/0000320193-26-000073.txt
4/A              SOME AMENDER LLC                                               1500000     20260724    edgar/data/1500000/0001500000-26-000009.txt
13F-HR           BANQUE PICTET & CIE SA                                         1535602     20260724    edgar/data/1535602/0001535602-26-000012.txt
SC 13D/A         ICAHN CARL C                                                   921669      20260724    edgar/data/921669/0000921669-26-000045.txt
10-K             SOME BORING CO                                                 111111      20260724    edgar/data/111111/0001111111-26-000001.txt
"""


def test_parses_rows_including_multiword_forms():
    rows = daily_index.parse_daily_index(IDX)
    assert len(rows) == 5
    by_form = {r["form"]: r for r in rows}
    assert by_form["SC 13D/A"]["company"] == "ICAHN CARL C"      # multi-word form kept
    assert by_form["SC 13D/A"]["cik"] == "921669"
    assert by_form["4"]["accession"] == "0000320193-26-000073"  # extracted from filename
    assert by_form["13F-HR"]["date"] == "20260724"


def test_header_and_malformed_lines_are_skipped():
    # nothing before the dashed separator, and a junk line with too few fields
    rows = daily_index.parse_daily_index("garbage header\nno separator here\n")
    assert rows == []


def test_ciks_for_filters_by_form_and_dedups(monkeypatch):
    monkeypatch.setattr(daily_index, "fetch_daily_index",
                        lambda d: daily_index.parse_daily_index(IDX))
    import datetime
    d = datetime.date(2026, 7, 24)

    form4 = daily_index.ciks_for(d, {"4", "4/A"})
    assert form4 == ["0001214156", "0001500000"]  # zero-padded, first-seen order
    assert daily_index.ciks_for(d, {"13F-HR"}) == ["0001535602"]
    assert daily_index.ciks_for(d, {"SC 13D", "SC 13D/A"}) == ["0000921669"]
    # cap bounds the count
    assert len(daily_index.ciks_for(d, {"4", "4/A", "13F-HR"}, limit=1)) == 1
