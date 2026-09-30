"""The daily 13F crawl reads a window of daily indexes, skipping what it has."""
from contextlib import contextmanager
from datetime import date


def test_the_13f_run_reads_back_over_days_already_published(monkeypatch):
    """A 5am run reading only its own date's index — published that evening —
    found almost nothing; the window reaches the days before it."""
    from src import runtime
    from src.db import pg
    from src.ingest import thirteenf

    asked, marked, ingested = [], [], []

    def between(start, end, forms, label):
        asked.append((start, end, forms))
        return [{"cik": 1, "accession": "old", "filed": "2026-09-28"},
                {"cik": 2, "accession": "new", "filed": "2026-09-29"},
                {"cik": 3, "accession": "failed", "filed": "2026-09-29"}]

    @contextmanager
    def connect():
        yield object()

    monkeypatch.setattr(runtime, "filings_between", between)
    monkeypatch.setattr(pg, "connect", connect)
    monkeypatch.setattr(pg, "cusip_map", lambda conn: {})
    monkeypatch.setattr(pg, "seen_among", lambda conn, accs: {"old"})
    monkeypatch.setattr(pg, "mark_seen", lambda conn, fs: marked.extend(fs))
    def ingest(fs, done=None, **k):
        ingested.extend(fs)
        done.extend(f for f in fs if f["accession"] != "failed")
        return len(fs)

    monkeypatch.setattr(thirteenf, "ingest_institutional_filings", ingest)
    monkeypatch.delenv("THIRTEENF_CIKS", raising=False)

    runtime._ingest_13f(object(), "2026-09-30")
    start, end, forms = asked[0]
    assert end == date(2026, 9, 30) and (end - start).days == runtime.THIRTEENF_LOOKBACK_DAYS
    assert forms == {"13F-HR", "13F-HR/A"}
    assert [f["accession"] for f in ingested] == ["new", "failed"]
    # A filing whose fetch failed is not marked seen, so the next run retries it.
    assert [f["accession"] for f in marked] == ["new"]
