"""The splits run covers companies SEC's ticker file has dropped."""
from __future__ import annotations

from src import runtime


def test_a_delisted_company_keeps_its_splits(monkeypatch):
    monkeypatch.setattr("src.db.pg.all_symbols", lambda conn: [
        {"ticker": "AHT", "cik": 1232582}, {"ticker": "SNEX", "cik": 1}])
    monkeypatch.setattr("src.ingest.symbols.fetch_symbols", lambda: [
        {"ticker": "SNEX", "cik": 913760}])
    # AHT left SEC's file; where both name a ticker, SEC's CIK is the current one.
    assert runtime._split_symbols(object()) == {"AHT": 1232582, "SNEX": 913760}


def test_without_a_database_the_run_reads_secs_file():
    assert runtime._split_symbols(None) is None


def test_the_job_passes_them_on(monkeypatch):
    seen = {}
    monkeypatch.setattr(runtime, "_split_symbols", lambda conn: {"AHT": 1232582})
    monkeypatch.setattr("src.ingest.splits.ingest_splits",
                        lambda symbols=None, **kw: seen.update(symbols=symbols) or 0)
    runtime._ingest_splits("2026-12-26", pg_conn=object())
    assert seen["symbols"] == {"AHT": 1232582}
