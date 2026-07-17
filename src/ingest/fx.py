"""ECB euro foreign-exchange reference rates — public domain, redistributable.

    daily (latest):  https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml
    full history:    https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.xml

Rates are EUR-referenced (1 EUR = `rate` units of `quote`), so every row is
base=EUR. The daily file holds one publishing day (~30 currencies); the history
file holds the full series. `parse_ecb_xml` is pure and fixture-tested; `_get`
hits the network. No key, no ccxt. Single canonical source, so no provider
registry (unlike eod/crypto). Attribution to the ECB is required.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from typing import TYPE_CHECKING

from src.ingest.base import BaseScraper

if TYPE_CHECKING:
    import polars as pl

DAILY_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
HIST_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.xml"


def parse_ecb_xml(text: str) -> list[dict]:
    """ECB gesmes XML -> rows {base, quote, dt, rate}. Handles daily (one time
    Cube) and history (many). Namespace-agnostic (matches on local tag name)."""
    root = ET.fromstring(text)
    out: list[dict] = []
    for day in root.iter():
        if not (day.tag.endswith("Cube") and day.get("time")):
            continue
        dt = day.get("time")
        for c in day:
            cur, rate = c.get("currency"), c.get("rate")
            if cur and rate:
                try:
                    out.append({"base": "EUR", "quote": cur, "dt": dt, "rate": float(rate)})
                except ValueError:
                    continue  # e.g. rate="N/A"
    return out


def _get(url: str) -> str:
    import httpx

    r = httpx.get(url, timeout=30, headers={"User-Agent": "findata/0.1"})
    r.raise_for_status()
    return r.text


class EcbFxScraper(BaseScraper):
    source = "ecb"
    dataset = "fx"

    def __init__(self, data_dir=None, full_history: bool = False) -> None:
        super().__init__(data_dir)
        self.full_history = full_history

    def fetch(self, date: str) -> Path:
        bdir = self.bronze_dir(date)
        bdir.mkdir(parents=True, exist_ok=True)
        url = HIST_URL if self.full_history else DAILY_URL
        (bdir / "eurofxref.xml").write_text(_get(url))
        return bdir

    def parse(self, bronze_dir: Path) -> "pl.DataFrame":
        import polars as pl

        rows = parse_ecb_xml((bronze_dir / "eurofxref.xml").read_text())
        schema = {"base": pl.Utf8, "quote": pl.Utf8, "dt": pl.Utf8, "rate": pl.Float64}
        return pl.DataFrame(rows, schema=schema)
