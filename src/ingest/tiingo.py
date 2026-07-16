"""Tiingo end-of-day bars: free JSON EOD API (requires TIINGO_API_KEY).

    GET https://api.tiingo.com/tiingo/daily/{ticker}/prices?startDate=&endDate=&token=
    -> [{"date":"2026-07-15T00:00:00Z","open":..,"high":..,"low":..,"close":..,
         "volume":..,"adjClose":..}, ...]

Tiingo returns raw OHLCV plus split/dividend-adjusted fields, so `adj_close` is
real (not a copy of close). The daily job requests startDate=endDate=as_of; a
missing/unknown ticker (404) is skipped, not fatal. `parse_tiingo_json` is pure
and fixture-tested; `fetch` hits the network.

Licensing: Tiingo's free tier is non-commercial; a paid tier is required to
redistribute these bars in the product (see plan.md licensing rule).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING

from src.ingest.base import BaseScraper

if TYPE_CHECKING:
    import polars as pl

BASE = "https://api.tiingo.com/tiingo/daily"
_SCHEMA_KEYS = ("symbol", "dt", "open", "high", "low", "close", "volume",
                "adj_close", "source")


def parse_tiingo_json(data: list[dict], symbol: str) -> list[dict]:
    out: list[dict] = []
    for b in data:
        try:
            out.append({
                "symbol": symbol.upper(),
                "dt": b["date"][:10],
                "open": float(b["open"]), "high": float(b["high"]),
                "low": float(b["low"]), "close": float(b["close"]),
                "volume": int(b.get("volume") or 0),
                "adj_close": float(b.get("adjClose", b["close"])),
                "source": "tiingo",
            })
        except (KeyError, TypeError, ValueError):
            continue  # skip malformed bar
    return out


def _get(symbol: str, date: str, token: str, full_history: bool) -> str:
    import httpx

    params = {"format": "json", "token": token}
    if not full_history:
        params["startDate"] = date
        params["endDate"] = date
    r = httpx.get(f"{BASE}/{symbol.lower()}/prices", params=params,
                  timeout=30, headers={"User-Agent": "findata/0.1"})
    if r.status_code == 404:
        return "[]"  # ticker not covered by Tiingo -> no bars, not an error
    r.raise_for_status()
    return r.text


class TiingoEodScraper(BaseScraper):
    source = "tiingo"
    dataset = "eod"

    def __init__(self, symbols: list[str], data_dir=None,
                 token: str | None = None, full_history: bool = False) -> None:
        super().__init__(data_dir)
        self.symbols = [s.upper() for s in symbols]
        self.token = token or os.environ.get("TIINGO_API_KEY", "")
        self.full_history = full_history
        self._date: str | None = None

    def fetch(self, date: str) -> Path:
        if not self.token:
            raise RuntimeError("TIINGO_API_KEY not set")
        self._date = date
        bdir = self.bronze_dir(date)
        bdir.mkdir(parents=True, exist_ok=True)
        for sym in self.symbols:
            (bdir / f"{sym}.json").write_text(_get(sym, date, self.token, self.full_history))
        return bdir

    def parse(self, bronze_dir: Path) -> "pl.DataFrame":
        import polars as pl

        rows: list[dict] = []
        for f in sorted(bronze_dir.glob("*.json")):
            rows += parse_tiingo_json(json.loads(f.read_text()), f.stem)
        schema = {"symbol": pl.Utf8, "dt": pl.Utf8, "open": pl.Float64,
                  "high": pl.Float64, "low": pl.Float64, "close": pl.Float64,
                  "volume": pl.Int64, "adj_close": pl.Float64, "source": pl.Utf8}
        return pl.DataFrame(rows, schema=schema)
