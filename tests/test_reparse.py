"""Rebuild silver from bronze without touching the network."""
from __future__ import annotations

import json

import pytest

pytest.importorskip("polars")

CF = {"cik": 320193, "facts": {"us-gaap": {
    "Revenues": {"units": {"USD": [
        {"start": "2024-01-01", "end": "2024-12-31", "fp": "FY", "fy": 2024,
         "filed": "2025-02-01", "val": 1000}]}},
    "NetIncomeLoss": {"units": {"USD": [
        {"start": "2024-01-01", "end": "2024-12-31", "fp": "FY", "fy": 2024,
         "filed": "2025-02-01", "val": 250}]}},
}}}


def _bronze(tmp_path, dt, ciks):
    d = tmp_path / "bronze" / "edgar" / "financials_std" / f"dt={dt}"
    d.mkdir(parents=True)
    for cik in ciks:
        (d / f"CIK{cik}.json").write_text(json.dumps(CF))
    return d


def test_reparse_rebuilds_silver_from_bronze_offline(tmp_path, monkeypatch):
    import polars as pl

    from src.ingest.reparse import reparse_partition

    # any network call would raise -> proves the rebuild is offline
    monkeypatch.setattr("src.transform.normalize._fetch",
                        lambda cik: (_ for _ in ()).throw(AssertionError("network!")))
    _bronze(tmp_path, "2026-08-05", ["0000320193", "0000789019"])

    rows, companies = reparse_partition(
        "2026-08-05", cik_to_ticker={"320193": "AAPL", "789019": "MSFT"},
        data_dir=str(tmp_path))
    assert companies == 2 and rows > 0

    parts = sorted((tmp_path / "silver" / "financials_std" / "dt=2026-08-05").glob("*.parquet"))
    assert parts
    df = pl.concat([pl.read_parquet(p) for p in parts])
    assert set(df["symbol"].unique()) == {"AAPL", "MSFT"}   # CIK -> ticker applied
    assert set(df["cik"].unique()) == {320193, 789019}


def test_reparse_replaces_a_clobbered_partition(tmp_path, monkeypatch):
    import polars as pl

    from src.ingest.reparse import reparse_partition

    _bronze(tmp_path, "2026-08-05", ["0000320193"])
    out = tmp_path / "silver" / "financials_std" / "dt=2026-08-05"
    out.mkdir(parents=True)
    pl.DataFrame({"junk": [1]}).write_parquet(out / "part-stale-0000.parquet")

    reparse_partition("2026-08-05", cik_to_ticker={"320193": "AAPL"},
                      data_dir=str(tmp_path))
    names = [p.name for p in out.glob("*.parquet")]
    assert all("stale" not in n for n in names)   # stale part removed
    assert names                                   # rebuilt from bronze


def test_reparse_missing_bronze_raises(tmp_path):
    from src.ingest.reparse import reparse_partition

    with pytest.raises(FileNotFoundError):
        reparse_partition("2099-01-01", data_dir=str(tmp_path))
