"""Provider-agnostic crypto OHLCV ingest.

Same shape as `ingest/eod.py`: a CryptoProvider is a thin adapter (raw fetch +
pure parse) plus licensing metadata; `CryptoScraper` drives any of them into the
`crypto_ohlcv` silver. Pick the exchange with `CRYPTO_PROVIDER` (default coinbase;
Binance has deeper coverage but 451-blocks some jurisdictions incl. the US).

Crypto exchange data is not SIP-licensed, but that does not make it ours to
resell: each exchange attaches its own terms. Coinbase's Market Data Terms grant
use "exclusively for you or your entity's personal or research purposes" and
route redistribution through authorised partners, so both adapters here are
internal-only until a redistribution agreement is signed. Direct public REST
(no ccxt, no key) keeps deps light and parsers unit-testable.
"""
from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from datetime import date as date_cls
from pathlib import Path
from typing import TYPE_CHECKING

from src.ingest.base import BaseScraper

if TYPE_CHECKING:
    import polars as pl

DEFAULT_PAIRS = ["BTC/USD", "ETH/USD", "SOL/USD"]


def _iso(epoch_sec: int) -> str:
    return datetime.fromtimestamp(epoch_sec, tz=UTC).strftime("%Y-%m-%d %H:%M:%S")


# --- pure parsers -----------------------------------------------------------

def parse_binance(text: str, pair: str, interval: str) -> list[dict]:
    """Binance klines: [openTime(ms), open, high, low, close, volume, ...]."""
    out: list[dict] = []
    for k in json.loads(text):
        out.append({
            "exchange": "binance", "pair": pair, "interval": interval,
            "ts": _iso(int(k[0]) // 1000),
            "open": float(k[1]), "high": float(k[2]), "low": float(k[3]),
            "close": float(k[4]), "volume": float(k[5]),
        })
    return out


def parse_coinbase(text: str, pair: str, interval: str) -> list[dict]:
    """Coinbase candles: [time(sec), low, high, open, close, volume] (note order)."""
    out: list[dict] = []
    for c in json.loads(text):
        out.append({
            "exchange": "coinbase", "pair": pair, "interval": interval,
            "ts": _iso(int(c[0])),
            "open": float(c[3]), "high": float(c[2]), "low": float(c[1]),
            "close": float(c[4]), "volume": float(c[5]),
        })
    return out


# --- raw fetch (network) ----------------------------------------------------

#: Days a daily run re-reads, so a missed or part-formed day heals.
RECENT_DAYS = 30

_TF_BINANCE = {"1d": "1d", "1h": "1h"}
_TF_COINBASE = {"1d": 86400, "1h": 3600}


def _binance_symbol(pair: str) -> str:
    base, quote = pair.split("/")
    return f"{base}{'USDT' if quote == 'USD' else quote}"  # Binance quotes USD as USDT


def _binance_raw(pair: str, interval: str, full_history: bool) -> str:
    import httpx

    limit = 1000 if full_history else RECENT_DAYS + 1
    url = (f"https://api.binance.com/api/v3/klines?symbol={_binance_symbol(pair)}"
           f"&interval={_TF_BINANCE[interval]}&limit={limit}")
    r = httpx.get(url, timeout=30, headers={"User-Agent": "findata/0.1"})
    r.raise_for_status()
    return r.text


def _coinbase_raw(pair: str, interval: str, full_history: bool) -> str:
    import httpx

    sym = pair.replace("/", "-")
    url = (f"https://api.exchange.coinbase.com/products/{sym}/candles"
           f"?granularity={_TF_COINBASE[interval]}")
    r = httpx.get(url, timeout=30, headers={"User-Agent": "findata/0.1"})
    r.raise_for_status()
    return r.text


@dataclass(frozen=True)
class CryptoProvider:
    name: str
    redistributable: bool
    license: str
    fetch_raw: Callable[[str, str, bool], str]        # (pair, interval, full) -> raw
    parse: Callable[[str, str, str], list[dict]]      # (raw, pair, interval) -> rows


PROVIDERS: dict[str, CryptoProvider] = {
    "binance": CryptoProvider("binance", False, "Binance API terms: no redistribution",
                              _binance_raw, parse_binance),
    "coinbase": CryptoProvider("coinbase", False,
                               "Coinbase Market Data Terms: personal or research use only",
                               _coinbase_raw, parse_coinbase),
}


def get_provider(provider: str | CryptoProvider | None = None) -> CryptoProvider:
    if isinstance(provider, CryptoProvider):
        return provider
    name = provider or os.environ.get("CRYPTO_PROVIDER", "coinbase")
    if name not in PROVIDERS:
        raise KeyError(f"unknown crypto provider {name!r}; have {sorted(PROVIDERS)}")
    return PROVIDERS[name]


class CryptoScraper(BaseScraper):
    dataset = "crypto_ohlcv"

    def __init__(self, pairs: list[str], provider: str | CryptoProvider | None = None,
                 interval: str = "1d", data_dir=None, full_history: bool = False) -> None:
        super().__init__(data_dir)
        self.provider = get_provider(provider)
        self.source = self.provider.name
        self.pairs = [p.upper() for p in pairs]
        self.interval = interval
        self.full_history = full_history
        self._date: str | None = None

    def fetch(self, date: str) -> Path:
        self._date = date
        bdir = self.bronze_dir(date)
        bdir.mkdir(parents=True, exist_ok=True)
        for pair in self.pairs:
            raw = self.provider.fetch_raw(pair, self.interval, self.full_history)
            (bdir / f"{pair.replace('/', '-')}.json").write_text(raw)
        return bdir

    def parse(self, bronze_dir: Path) -> "pl.DataFrame":
        import polars as pl

        rows: list[dict] = []
        for f in sorted(bronze_dir.glob("*.json")):
            pair = f.stem.replace("-", "/")
            bars = self.provider.parse(f.read_text(), pair, self.interval)
            if not self.full_history and self._date:
                # The run date's bar is still trading. Keeping it alone stored
                # every day part-formed and never went back for a missed one;
                # the days before it are complete and replace what was stored.
                since = (date_cls.fromisoformat(self._date) - timedelta(days=RECENT_DAYS)).isoformat()
                bars = [b for b in bars if since <= b["ts"][:10] <= self._date]
            rows += bars
        schema = {"exchange": pl.Utf8, "pair": pl.Utf8, "interval": pl.Utf8,
                  "ts": pl.Utf8, "open": pl.Float64, "high": pl.Float64,
                  "low": pl.Float64, "close": pl.Float64, "volume": pl.Float64}
        return pl.DataFrame(rows, schema=schema)
