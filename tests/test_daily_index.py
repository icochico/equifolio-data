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


# The quarterly full index: same columns, but the date is printed 2026-12-11.
FULL = """Description:           Master Index of EDGAR Dissemination Feed by Form Type
Last Data Received:    December 12, 2026
Comments:              webmaster@sec.gov

Form Type   Company Name                                                  CIK         Date Filed  File Name
---------------------------------------------------------------------------------------------------------------------------------------------
10-K             CIENA CORP                                                    936395      2026-12-11  edgar/data/936395/0001628280-26-078523.txt
4                COOK TIMOTHY D                                                 1214156     2026-12-10  edgar/data/1214156/0000320193-26-000099.txt
10-Q             SOME BORING CO                                                 111111      2026-12-11  edgar/data/111111/0001111111-26-000002.txt
"""


def _sec(monkeypatch, *, daily=None, full=FULL, calls=None):
    """sec.get_text: the daily file answers `daily` (an exception to raise, or
    text), the quarterly full index answers `full` (likewise)."""
    import urllib.error

    from src.ingest import sec

    daily_index._FULL_CACHE.clear()

    def get_text(url):
        if calls is not None:
            calls.append(url)
        answer = full if "/full-index/" in url else daily
        if answer is None:
            raise urllib.error.HTTPError(url, 404, "Not Found (S3 AccessDenied)", {}, None)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(sec, "get_text", get_text)


def test_full_index_dates_read_as_the_daily_index_prints_them():
    rows = daily_index.parse_daily_index(FULL)
    assert [r["date"] for r in rows] == ["20261211", "20261210", "20261211"]
    assert rows[0]["accession"] == "0001628280-26-078523"


def test_a_missing_daily_file_is_read_from_the_quarterly_full_index(monkeypatch):
    # SEC stopped publishing daily-index files after 4 December 2026 (403 S3
    # AccessDenied); the quarterly full index still lists every filing.
    import datetime

    _sec(monkeypatch)
    rows = daily_index.fetch_daily_index(datetime.date(2026, 12, 11))
    assert [r["accession"] for r in rows] == ["0001628280-26-078523", "0001111111-26-000002"]
    assert daily_index.fetch_daily_index_strict(datetime.date(2026, 12, 10))[0]["form"] == "4"


def test_a_quiet_day_the_full_index_covers_is_empty_not_unknown(monkeypatch):
    import datetime

    _sec(monkeypatch)
    assert daily_index.fetch_daily_index_strict(datetime.date(2026, 12, 6)) == []


def test_a_day_past_the_full_index_keeps_the_daily_answer(monkeypatch):
    import datetime
    import urllib.error

    _sec(monkeypatch)  # daily 404, full index ends on the 11th
    assert daily_index.fetch_daily_index_strict(datetime.date(2026, 12, 14)) == []
    _sec(monkeypatch, daily=urllib.error.URLError("down"))
    assert daily_index.fetch_daily_index_strict(datetime.date(2026, 12, 14)) is None


def test_both_indexes_unreadable_is_unknown(monkeypatch):
    import datetime
    import urllib.error

    _sec(monkeypatch, daily=urllib.error.URLError("down"), full=urllib.error.URLError("down"))
    assert daily_index.fetch_daily_index_strict(datetime.date(2026, 12, 11)) is None
    assert daily_index.fetch_daily_index(datetime.date(2026, 12, 11)) == []


def test_the_full_index_is_fetched_once_per_quarter(monkeypatch):
    import datetime

    calls: list[str] = []
    _sec(monkeypatch, calls=calls)
    for day in (7, 8, 9, 10, 11):
        daily_index.fetch_daily_index(datetime.date(2026, 12, day))
    assert sum("/full-index/2026/QTR4/" in u for u in calls) == 1


def test_a_published_daily_file_is_used_as_before(monkeypatch):
    import datetime

    calls: list[str] = []
    _sec(monkeypatch, daily=IDX, calls=calls)
    assert len(daily_index.fetch_daily_index(datetime.date(2026, 7, 24))) == 5
    assert not any("/full-index/" in u for u in calls)
