"""Crypto OHLCV: exchange parsers (differing field orders) + provider-driven scraper."""
from __future__ import annotations

import json

import pytest

from src.ingest.crypto import (
    CryptoProvider,
    CryptoScraper,
    get_provider,
    parse_binance,
    parse_coinbase,
)

# Binance klines: [openTime(ms), open, high, low, close, volume, ...]
BINANCE = json.dumps([
    [1752710400000, "60000.0", "61000.0", "59500.0", "60500.0", "1234.5", 0],
    [1752796800000, "60500.0", "62000.0", "60100.0", "61800.0", "2222.2", 0],
])
# Coinbase candles: [time(sec), low, high, open, close, volume]
COINBASE = json.dumps([
    [1752796800, 60100.0, 62000.0, 60500.0, 61800.0, 2222.2],
    [1752710400, 59500.0, 61000.0, 60000.0, 60500.0, 1234.5],
])


def test_binance_parse_maps_ohlcv():
    rows = parse_binance(BINANCE, "BTC/USD", "1d")
    assert rows[0]["ts"] == "2025-07-17 00:00:00"    # ms -> UTC
    assert rows[0]["open"] == 60000.0 and rows[0]["close"] == 60500.0
    assert rows[0]["exchange"] == "binance" and rows[0]["pair"] == "BTC/USD"


def test_coinbase_parse_respects_low_high_open_close_order():
    rows = parse_coinbase(COINBASE, "BTC/USD", "1d")
    r = rows[0]  # the 2025-07-18 candle
    assert r["ts"] == "2025-07-18 00:00:00"
    assert r["open"] == 60500.0 and r["high"] == 62000.0
    assert r["low"] == 60100.0 and r["close"] == 61800.0   # not transposed


def test_provider_registry_default_and_unknown(monkeypatch):
    monkeypatch.delenv("CRYPTO_PROVIDER", raising=False)
    assert get_provider().name == "coinbase"          # US-accessible default
    monkeypatch.setenv("CRYPTO_PROVIDER", "binance")
    assert get_provider().name == "binance"
    with pytest.raises(KeyError):
        get_provider("kraken")


def test_scraper_drives_provider_and_keeps_the_recent_days(tmp_path):
    pytest.importorskip("polars")
    import polars as pl

    fake = CryptoProvider(
        "fake", True, "test",
        fetch_raw=lambda pair, interval, full: "RAW",
        parse=lambda text, pair, interval: [
            {"exchange": "fake", "pair": pair, "interval": interval,
             "ts": "2026-07-16 00:00:00", "open": 1.0, "high": 2.0, "low": 0.5,
             "close": 1.5, "volume": 10.0},
            {"exchange": "fake", "pair": pair, "interval": interval,
             "ts": "2026-03-01 00:00:00", "open": 1.0, "high": 2.0, "low": 0.5,
             "close": 9.0, "volume": 10.0},
            {"exchange": "fake", "pair": pair, "interval": interval,
             "ts": "2026-07-17 00:00:00", "open": 1.5, "high": 2.5, "low": 1.4,
             "close": 2.0, "volume": 20.0},
        ],
    )
    silver = CryptoScraper(["BTC/USD"], provider=fake, data_dir=tmp_path).run("2026-07-17")

    assert (tmp_path / "bronze" / "fake" / "crypto_ohlcv" / "dt=2026-07-17"
            / "BTC-USD.json").exists()
    df = pl.read_parquet(silver)
    # The day before is complete now, and replaces the part-formed bar stored
    # on its own day; a bar months old is not reloaded.
    assert df["ts"].to_list() == ["2026-07-16 00:00:00", "2026-07-17 00:00:00"]
    assert df["close"].to_list() == [1.5, 2.0] and df["pair"][0] == "BTC/USD"
