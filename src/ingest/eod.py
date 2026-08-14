"""Provider-agnostic EOD ingest.

The product is itself a data vendor, so it must not be locked to any single price
source, and it must track which sources it may legally redistribute. An EodProvider
is a thin adapter (raw fetch + pure parse) plus licensing metadata; `EodScraper`
drives any of them into the same `eod_bars` silver. Pick the vendor with the
`EOD_PROVIDER` env var (or pass one in).

Redistribution reality: no free source licenses US equity EOD for redistribution.
Free adapters (tiingo, stooq) are `redistributable=False` — fine for dev, gated
out of the paid tier. Production points `EOD_PROVIDER` at a licensed feed whose
adapter is registered with `redistributable=True`.
"""
from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from src.ingest.base import BaseScraper

if TYPE_CHECKING:
    import polars as pl

_SCHEMA = None  # built lazily to keep polars out of the import path


def _schema():
    global _SCHEMA
    if _SCHEMA is None:
        import polars as pl

        _SCHEMA = {"symbol": pl.Utf8, "dt": pl.Utf8, "open": pl.Float64,
                   "high": pl.Float64, "low": pl.Float64, "close": pl.Float64,
                   "volume": pl.Int64, "adj_close": pl.Float64, "source": pl.Utf8}
    return _SCHEMA


@dataclass(frozen=True)
class EodProvider:
    name: str
    redistributable: bool
    license: str
    #: (symbol, date, full_history) -> raw payload text (written verbatim to bronze)
    fetch_raw: Callable[[str, str, bool], str]
    #: (raw_text, symbol) -> canonical eod rows (full history; caller filters by date)
    parse: Callable[[str, str], list[dict]]
    #: bronze file extension for the raw payload
    ext: str = "txt"


# --- adapters (delegate to the per-vendor pure fns) -------------------------

def _tiingo_raw(symbol: str, date: str, full_history: bool) -> str:
    from src.ingest.tiingo import _get

    return _get(symbol, date, os.environ.get("TIINGO_API_KEY", ""), full_history)


def _tiingo_parse(text: str, symbol: str) -> list[dict]:
    from src.ingest.tiingo import parse_tiingo_json

    return parse_tiingo_json(json.loads(text), symbol)


def _yahoo_raw(symbol: str, date: str, full_history: bool) -> str:
    from src.ingest.yahoo_eod import fetch_raw

    return fetch_raw(symbol, date, full_history)


def _yahoo_parse(text: str, symbol: str) -> list[dict]:
    from src.ingest.yahoo_eod import parse

    return parse(text, symbol)


def _stooq_raw(symbol: str, date: str, full_history: bool) -> str:
    from src.ingest.stooq import BASE, _get

    return _get(f"{BASE}?s={symbol.lower()}.us&i=d")


def _stooq_parse(text: str, symbol: str) -> list[dict]:
    from src.ingest.stooq import parse_stooq_csv

    return parse_stooq_csv(text, symbol)


PROVIDERS: dict[str, EodProvider] = {
    "tiingo": EodProvider("tiingo", False, "Tiingo free tier (non-commercial)",
                          _tiingo_raw, _tiingo_parse, ext="json"),
    "stooq": EodProvider("stooq", False, "Stooq personal-use; endpoint PoW-gated",
                         _stooq_raw, _stooq_parse, ext="csv"),
    # No account needed and it actually works, unlike stooq. Internal serving
    # only: Yahoo grants no redistribution right, so the paid tier must never
    # be backed by this — see redistributable_providers().
    "yahoo": EodProvider("yahoo", False, "Yahoo Finance ToS: no redistribution",
                         _yahoo_raw, _yahoo_parse, ext="json"),
}


def get_provider(provider: str | EodProvider | None = None) -> EodProvider:
    if isinstance(provider, EodProvider):
        return provider
    name = provider or os.environ.get("EOD_PROVIDER", "tiingo")
    if name not in PROVIDERS:
        raise KeyError(f"unknown EOD provider {name!r}; have {sorted(PROVIDERS)}")
    return PROVIDERS[name]


def redistributable_providers() -> list[str]:
    """Providers whose license permits redistribution (safe for the paid tier)."""
    return sorted(p.name for p in PROVIDERS.values() if p.redistributable)


class EodScraper(BaseScraper):
    dataset = "eod"

    def __init__(self, symbols: list[str], provider: str | EodProvider | None = None,
                 data_dir=None, full_history: bool = False) -> None:
        super().__init__(data_dir)
        self.provider = get_provider(provider)
        self.source = self.provider.name  # bronze path is per-vendor for provenance
        self.symbols = [s.upper() for s in symbols]
        self.full_history = full_history
        self._date: str | None = None

    def fetch(self, date: str) -> Path:
        self._date = date
        bdir = self.bronze_dir(date)
        bdir.mkdir(parents=True, exist_ok=True)
        for sym in self.symbols:
            raw = self.provider.fetch_raw(sym, date, self.full_history)
            (bdir / f"{sym}.{self.provider.ext}").write_text(raw)
        return bdir

    def parse(self, bronze_dir: Path) -> "pl.DataFrame":
        import polars as pl

        rows: list[dict] = []
        for f in sorted(bronze_dir.glob(f"*.{self.provider.ext}")):
            bars = self.provider.parse(f.read_text(), f.stem)
            if not self.full_history and self._date:
                bars = [b for b in bars if b["dt"] == self._date]
            rows += bars
        return pl.DataFrame(rows, schema=_schema())
