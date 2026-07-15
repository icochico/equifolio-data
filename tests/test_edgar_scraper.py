"""EDGAR scraper wiring (paths + config) — no network/polars needed to import."""
from __future__ import annotations

from src.ingest.edgar import EdgarFundamentalsScraper


def test_scraper_paths_and_cik_padding() -> None:
    s = EdgarFundamentalsScraper(cik="320193", data_dir="/tmp/findata")
    assert s.cik == "0000320193"
    assert s.bronze_dir("2026-07-15").as_posix().endswith(
        "bronze/edgar/financials_std/dt=2026-07-15"
    )
    assert s.silver_path("2026-07-15").as_posix().endswith(
        "silver/financials_std/dt=2026-07-15/data.parquet"
    )
