"""EDGAR fundamentals scraper: companyfacts -> bronze (raw JSON) -> silver
(standardized financials_std rows via the normalization core).

companyfacts is full-history, so `date` is just the run/partition date; the raw
payload is stored immutably in bronze and re-parsed from there if the map changes.
polars is imported lazily (only at parse/write) so the module stays import-light.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

from src.ingest.base import BaseScraper
from src.transform import normalize

if TYPE_CHECKING:
    import polars as pl


class EdgarFundamentalsScraper(BaseScraper):
    source = "edgar"
    dataset = "financials_std"

    def __init__(self, cik: str, data_dir=None) -> None:
        super().__init__(data_dir)
        self.cik = str(cik).zfill(10)

    def fetch(self, date: str) -> Path:
        bdir = self.bronze_dir(date)
        bdir.mkdir(parents=True, exist_ok=True)
        cf = normalize._fetch(self.cik)
        (bdir / f"CIK{self.cik}.json").write_text(json.dumps(cf))
        return bdir

    def parse(self, bronze_dir: Path) -> "pl.DataFrame":
        raw = json.loads(next(bronze_dir.glob("CIK*.json")).read_text())
        rows = normalize.standardize_company(raw)
        import polars as pl  # lazy

        return pl.DataFrame(rows)
