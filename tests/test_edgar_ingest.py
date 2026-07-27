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

    df = pl.read_parquet(tmp_path / "silver" / "financials_std" / "dt=2026-01-01" / "data.parquet")
    assert df["symbol"][0] == "AAPL" and df["cik"][0] == 320193   # stamped

    # already at the latest filing -> skipped, empty silver produced
    n2, changed2, ns2 = ingest_fundamentals(syms, "2026-01-02",
                                            state={"AAPL": "2025-02-01"}, data_dir=str(tmp_path))
    assert changed2 == [] and n2 == 0 and ns2 == {}
