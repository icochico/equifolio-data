"""Stooq end-of-day bars: free daily OHLCV CSV, no API key.

    https://stooq.com/q/d/l/?s=aapl.us&i=d   ->  Date,Open,High,Low,Close,Volume

Stooq returns full split/dividend-adjusted history, so `adj_close` mirrors close.
The daily job keeps only the bar dated `as_of` (incremental); `full_history=True`
keeps the whole series for backfill. `parse_stooq_csv` is pure and fixture-tested;
`fetch` hits the network.

Licensing: Stooq permits free personal/non-commercial use; confirm redistribution
terms before shipping these bars in the paid tier (see plan.md licensing rule).
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from src.ingest.base import BaseScraper

if TYPE_CHECKING:
    import polars as pl

BASE = "https://stooq.com/q/d/l/"


def parse_stooq_csv(text: str, symbol: str) -> list[dict]:
    lines = text.strip().splitlines()
    if not lines or not lines[0].lower().startswith("date"):
        return []  # stooq returns "N/D" (no data) or an HTML throttle page
    out: list[dict] = []
    for line in lines[1:]:
        parts = line.split(",")
        if len(parts) < 5:
            continue
        try:
            row = {
                "symbol": symbol.upper(),
                "dt": parts[0],
                "open": float(parts[1]), "high": float(parts[2]),
                "low": float(parts[3]), "close": float(parts[4]),
                "volume": int(float(parts[5])) if len(parts) > 5 and parts[5] else 0,
                "adj_close": float(parts[4]),
                "source": "stooq",
            }
        except ValueError:
            continue  # skip malformed / non-numeric rows
        out.append(row)
    return out


def is_challenge(text: str) -> bool:
    """Stooq now guards the CSV endpoint with a JS proof-of-work page; detect it
    so the job fails loudly instead of silently recording zero rows."""
    head = text.lstrip()[:200].lower()
    return head.startswith("<") or "requires javascript" in head or "__verify" in text


def _get(url: str) -> str:
    import httpx

    r = httpx.get(url, timeout=30, headers={"User-Agent": "findata/0.1"})
    r.raise_for_status()
    if is_challenge(r.text):
        raise RuntimeError("stooq served an anti-bot challenge, not CSV (endpoint throttled)")
    return r.text


class StooqEodScraper(BaseScraper):
    source = "stooq"
    dataset = "eod"

    def __init__(self, symbols: list[str], data_dir=None, full_history: bool = False) -> None:
        super().__init__(data_dir)
        self.symbols = [s.upper() for s in symbols]
        self.full_history = full_history
        self._date: str | None = None

    @staticmethod
    def _stooq_symbol(sym: str) -> str:
        return f"{sym.lower()}.us"

    def fetch(self, date: str) -> Path:
        self._date = date
        bdir = self.bronze_dir(date)
        bdir.mkdir(parents=True, exist_ok=True)
        for sym in self.symbols:
            url = f"{BASE}?s={self._stooq_symbol(sym)}&i=d"
            (bdir / f"{sym}.csv").write_text(_get(url))
        return bdir

    def parse(self, bronze_dir: Path) -> "pl.DataFrame":
        import polars as pl

        rows: list[dict] = []
        for f in sorted(bronze_dir.glob("*.csv")):
            bars = parse_stooq_csv(f.read_text(), f.stem)
            if not self.full_history and self._date:
                bars = [b for b in bars if b["dt"] == self._date]
            rows += bars
        schema = {"symbol": pl.Utf8, "dt": pl.Utf8, "open": pl.Float64,
                  "high": pl.Float64, "low": pl.Float64, "close": pl.Float64,
                  "volume": pl.Int64, "adj_close": pl.Float64, "source": pl.Utf8}
        return pl.DataFrame(rows, schema=schema)
