"""M0 smoke: the scraper contract is importable and behaves (no heavy deps)."""
from __future__ import annotations

import pytest

from src.ingest.base import BaseScraper


def test_base_scraper_is_abstract() -> None:
    with pytest.raises(TypeError):
        BaseScraper()  # abstract: fetch/parse unimplemented


def test_bronze_and_silver_paths() -> None:
    class Dummy(BaseScraper):
        source = "stooq"
        dataset = "eod"

        def fetch(self, date):  # pragma: no cover - stub
            ...

        def parse(self, bronze_dir):  # pragma: no cover - stub
            ...

    d = Dummy(data_dir="/tmp/findata")
    assert d.bronze_dir("2026-07-15").as_posix().endswith(
        "bronze/stooq/eod/dt=2026-07-15"
    )
    assert d.silver_path("2026-07-15").as_posix().endswith(
        "silver/eod/dt=2026-07-15/data.parquet"
    )
