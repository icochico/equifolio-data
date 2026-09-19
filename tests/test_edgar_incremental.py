"""Nightly companyfacts sweep narrowed to filers the daily index shows filing."""
from __future__ import annotations

from datetime import date

from src.ingest.edgar import XBRL_FORMS, changed_ciks


def _rows(*pairs):
    return [{"form": f, "cik": c, "accession": f"0000000000-26-{i:06d}", "date": "20260914"}
            for i, (f, c) in enumerate(pairs)]


def test_only_xbrl_forms_count_and_ciks_are_padded():
    days = {date(2026, 9, 14): _rows(("10-Q", "320193"), ("4", "111"), ("8-K", "222")),
            date(2026, 9, 15): _rows(("20-F/A", "1513845"), ("SC 13G", "333"))}
    got = changed_ciks(date(2026, 9, 14), date(2026, 9, 15), fetch=lambda d: days.get(d, []))
    assert got == {"0000320193", "0001513845"}


def test_an_unreadable_day_means_unknown_not_empty():
    def fetch(d):
        return None if d == date(2026, 9, 15) else _rows(("10-K", "1"))
    assert changed_ciks(date(2026, 9, 14), date(2026, 9, 16), fetch=fetch) is None


def test_amendments_and_foreign_annuals_are_covered():
    for f in ("10-K/A", "10-Q/A", "20-F", "40-F", "6-K"):
        assert f in XBRL_FORMS


def test_ingest_uses_an_injected_fetch(tmp_path):
    from src.ingest.edgar import ingest_fundamentals

    calls = []

    def fetch(cik):
        calls.append(cik)
        raise KeyError(cik)          # not in the archive: skipped, not fatal

    rows, changed, _ = ingest_fundamentals([{"cik": 1, "ticker": "X"}], "2026-09-18",
                                           data_dir=tmp_path, keep_bronze=False, fetch=fetch)
    assert calls == ["0000000001"] and rows == 0 and changed == []


def test_periodic_filings_map_each_filer_to_its_filings():
    from src.ingest.edgar import periodic_filings

    days = {date(2026, 9, 14): _rows(("20-F", "1046179"), ("4", "111"))}
    got = periodic_filings(date(2026, 9, 14), date(2026, 9, 14), fetch=lambda d: days.get(d, []))
    assert list(got) == ["0001046179"]
    assert got["0001046179"][0]["form"] == "20-F" and got["0001046179"][0]["filed"] == "2026-09-14"
