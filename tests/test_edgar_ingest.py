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
