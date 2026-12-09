"""EDGAR batch ingest: combined silver + change detection (no network)."""
from __future__ import annotations

import pytest

pytest.importorskip("polars")

_CF = {"cik": 1, "facts": {"us-gaap": {"Revenues": {"units": {"USD": [
    {"start": "2024-01-01", "end": "2024-12-31", "fp": "FY", "fy": 2024,
     "filed": "2025-02-01", "val": 1000},
]}}}}}


def test_ingest_fundamentals_writes_combined_silver_and_detects_change(tmp_path, monkeypatch):
    import polars as pl

    monkeypatch.setattr("src.transform.normalize._fetch", lambda cik: _CF)
    from src.ingest.edgar import ingest_fundamentals

    syms = [{"cik": "320193", "ticker": "AAPL"}]
    n, changed, new_state = ingest_fundamentals(syms, "2026-01-01", state={}, data_dir=str(tmp_path))
    assert changed == ["AAPL"] and new_state == {"AAPL": "2025-02-01"} and n >= 1

    part = tmp_path / "silver" / "financials_std" / "dt=2026-01-01"
    df = pl.read_parquet(sorted(part.glob("*.parquet"))[0])
    assert df["symbol"][0] == "AAPL" and df["cik"][0] == 320193   # stamped

    # already at the latest filing -> skipped, empty silver produced
    n2, changed2, ns2 = ingest_fundamentals(syms, "2026-01-02",
                                            state={"AAPL": "2025-02-01"}, data_dir=str(tmp_path))
    assert changed2 == [] and n2 == 0 and ns2 == {}


def test_chunked_ingest_writes_multiple_parts_and_loads_as_one(tmp_path, monkeypatch):
    """Universe-scale runs flush every `chunk_size` companies so memory stays
    bounded; the loader must see all parts as one partition."""
    import polars as pl

    monkeypatch.setattr("src.transform.normalize._fetch", lambda cik: _CF)
    from src.ingest.edgar import ingest_fundamentals
    from src.load.clickhouse import silver_files

    syms = [{"cik": str(1000 + i), "ticker": f"T{i}"} for i in range(5)]
    n, changed, _ = ingest_fundamentals(syms, "2026-01-03", state={},
                                        data_dir=str(tmp_path), chunk_size=2)
    files = silver_files(str(tmp_path), "financials_std", "2026-01-03")
    assert len(files) == 3                      # 2 + 2 + 1 companies
    assert len(changed) == 5

    total = sum(pl.read_parquet(f).height for f in files)
    assert total == n                           # every row landed in a part
    assert {t for f in files for t in pl.read_parquet(f)["symbol"]} == {f"T{i}" for i in range(5)}


def test_partial_run_never_clears_the_partition(tmp_path, monkeypatch):
    """The real-time poller passes state={} to force a re-fetch of a few filers.
    That must NOT be read as 'full rebuild' — doing so wiped the whole silver
    partition every 5 minutes, destroying a full-universe load."""
    import polars as pl

    monkeypatch.setattr("src.transform.normalize._fetch", lambda cik: _CF)
    from src.ingest.edgar import ingest_fundamentals
    from src.load.clickhouse import silver_files

    # a full universe rebuild
    universe = [{"cik": str(2000 + i), "ticker": f"U{i}"} for i in range(4)]
    ingest_fundamentals(universe, "2026-08-05", state={}, data_dir=str(tmp_path),
                        chunk_size=2, full_rebuild=True)
    after_full = len(silver_files(str(tmp_path), "financials_std", "2026-08-05"))
    assert after_full == 2

    # a realtime-style partial run (state={} but NOT a rebuild) must only ADD
    ingest_fundamentals([{"cik": "9999", "ticker": "RT"}], "2026-08-05", state={},
                        data_dir=str(tmp_path))
    files = silver_files(str(tmp_path), "financials_std", "2026-08-05")
    assert len(files) == after_full + 1
    syms = {s for f in files for s in pl.read_parquet(f)["symbol"]}
    assert syms == {"U0", "U1", "U2", "U3", "RT"}   # universe survived


def test_keep_bronze_false_skips_raw_json(tmp_path, monkeypatch):
    monkeypatch.setattr("src.transform.normalize._fetch", lambda cik: _CF)
    from src.ingest.edgar import ingest_fundamentals

    ingest_fundamentals([{"cik": "320193", "ticker": "AAPL"}], "2026-01-04", state={},
                        data_dir=str(tmp_path), keep_bronze=False)
    assert not (tmp_path / "bronze" / "edgar" / "financials_std" / "dt=2026-01-04").exists()
    assert silver_any(tmp_path, "2026-01-04")


def silver_any(root, dt) -> bool:
    return any((root / "silver" / "financials_std" / f"dt={dt}").glob("*.parquet"))


def _facts(filed: str) -> dict:
    return {
        "cik": 320193,
        "facts": {"us-gaap": {"Revenues": {"units": {"USD": [{
            "start": "2026-04-01", "end": "2026-06-30", "val": 100,
            "fy": 2026, "fp": "Q2", "form": "10-Q", "filed": filed,
        }]}}}},
    }


def test_bronze_is_not_rewritten_for_a_company_that_filed_nothing(tmp_path, monkeypatch):
    """companyfacts is cumulative, so re-storing an unchanged company writes a
    near-copy of the last one. Nine full-universe runs left 52,252 files and
    86 GB of duplicates against 12 GB of distinct content — the change detection
    existed, it just ran after the write."""
    from src.ingest import edgar
    from src.transform import normalize

    monkeypatch.setattr(normalize, "_fetch", lambda cik: _facts("2026-08-05"))
    syms = [{"cik": "0000320193", "ticker": "AAPL"}]

    # First run: nothing known, so the payload is stored.
    edgar.ingest_fundamentals(syms, "2026-09-01", state={}, data_dir=str(tmp_path))
    first = list((tmp_path / "bronze" / "edgar" / "financials_std").rglob("CIK*.json"))
    assert len(first) == 1, "a new company must be stored"

    # Second run, same latest filing: no new bronze copy.
    edgar.ingest_fundamentals(
        syms, "2026-09-02", state={"AAPL": "2026-08-05"}, data_dir=str(tmp_path))
    after = list((tmp_path / "bronze" / "edgar" / "financials_std").rglob("CIK*.json"))
    assert len(after) == 1, f"unchanged company was stored again: {after}"


def test_bronze_is_written_when_something_new_was_filed(tmp_path, monkeypatch):
    from src.ingest import edgar
    from src.transform import normalize

    monkeypatch.setattr(normalize, "_fetch", lambda cik: _facts("2026-11-01"))
    syms = [{"cik": "0000320193", "ticker": "AAPL"}]
    edgar.ingest_fundamentals(
        syms, "2026-11-02", state={"AAPL": "2026-08-05"}, data_dir=str(tmp_path))
    stored = list((tmp_path / "bronze" / "edgar" / "financials_std").rglob("CIK*.json"))
    assert len(stored) == 1, "a new filing must still be captured"


def _archive(path, cik="0000001000"):
    import json
    import zipfile
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(f"CIK{cik}.json", json.dumps({"cik": int(cik)}))


class _Body:
    """An HTTP response serving `data` from `start`, closing `short` bytes early."""

    def __init__(self, data: bytes, start: int = 0, short: int = 0):
        self.data, self.pos, self.end = data, start, len(data) - short
        self.status = 206 if start else 200
        self.headers = {"Content-Length": str(len(data) - start)}

    def read(self, n=-1):
        stop = self.end if n < 0 else min(self.end, self.pos + n)
        chunk = self.data[self.pos:stop]
        self.pos += len(chunk)
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _server(data: bytes, short: int = 0, drops: int = 1):
    """urlopen for a server that cuts the first `drops` responses `short`
    bytes early (every one when `drops` is None) and honours Range."""
    calls = []

    def urlopen(req, **_):
        rng = req.get_header("Range")
        start = int(rng.split("=")[1].rstrip("-")) if rng else 0
        calls.append(start)
        cut = short if drops is None or len(calls) <= drops else 0
        return _Body(data, start, cut)
    return urlopen, calls


def test_a_dropped_bulk_download_is_resumed_from_where_it_stopped(tmp_path, monkeypatch):
    """SEC closed the connection at 218 MB of the 1.4 GB archive on 9 December
    2026, and at 1.27 GB on the next try. The rest is asked for by range."""
    import urllib.request

    from src.ingest import edgar, sec

    fresh = tmp_path / "fresh.zip"
    _archive(fresh, "0000002000")
    urlopen, calls = _server(fresh.read_bytes(), short=40, drops=1)
    monkeypatch.setattr(sec, "_throttle", lambda: None)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    assert edgar.bulk_companyfacts(data_dir=str(tmp_path))("2000") == {"cik": 2000}
    assert calls == [0, len(fresh.read_bytes()) - 40]


def test_a_bulk_download_that_never_completes_keeps_the_archive_it_had(tmp_path, monkeypatch):
    """Before resuming, 218 MB of the archive replaced the good one and every
    reader failed with BadZipFile until it went a day stale. A download that
    stops moving is refused and the archive there is kept."""
    import os
    import time
    import urllib.request

    from src.ingest import edgar, sec

    bulk = tmp_path / "bulk"
    bulk.mkdir()
    _archive(bulk / "companyfacts.zip", "0000001000")
    old = (bulk / "companyfacts.zip").stat().st_mtime - 2 * 86400
    os.utime(bulk / "companyfacts.zip", (old, old))
    fresh = tmp_path / "fresh.zip"
    _archive(fresh, "0000002000")
    data = fresh.read_bytes()
    monkeypatch.setattr(sec, "_throttle", lambda: None)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    # Every response ends the same 40 bytes short of the end: the resumes stall.
    def urlopen(req, **_):
        return _Body(data, len(data) - 40 if req.get_header("Range") else 0, 40)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    with pytest.raises(OSError):
        edgar.bulk_companyfacts(data_dir=str(tmp_path))
    assert (bulk / "companyfacts.zip").stat().st_mtime == old
    kept = edgar.bulk_companyfacts(data_dir=str(tmp_path), max_age_hours=1e6)
    assert kept("1000") == {"cik": 1000}


def test_an_unreadable_bulk_archive_is_downloaded_again(tmp_path, monkeypatch):
    import urllib.request

    from src.ingest import edgar, sec

    bulk = tmp_path / "bulk"
    bulk.mkdir()
    (bulk / "companyfacts.zip").write_bytes(b"PK\x03\x04 not the whole archive")
    fresh = tmp_path / "fresh.zip"
    _archive(fresh, "0000002000")
    urlopen, _ = _server(fresh.read_bytes(), drops=0)
    monkeypatch.setattr(sec, "_throttle", lambda: None)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    assert edgar.bulk_companyfacts(data_dir=str(tmp_path))("2000") == {"cik": 2000}
