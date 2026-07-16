"""Tiingo EOD parser: maps JSON to eod_bars rows with real adj_close."""
from __future__ import annotations

from src.ingest.tiingo import parse_tiingo_json

DATA = [
    {"date": "2026-07-14T00:00:00.000Z", "open": 210.0, "high": 212.5, "low": 209.1,
     "close": 211.8, "volume": 45000000, "adjClose": 211.3},
    {"date": "2026-07-15T00:00:00.000Z", "open": 211.9, "high": 214.0, "low": 211.0,
     "close": 213.5, "volume": 48000000, "adjClose": 213.0},
]


def test_maps_json_to_canonical_rows_with_adjusted_close():
    rows = parse_tiingo_json(DATA, "aapl")
    assert len(rows) == 2
    r = rows[1]
    assert r["symbol"] == "AAPL" and r["dt"] == "2026-07-15"
    assert r["close"] == 213.5 and r["adj_close"] == 213.0   # distinct from close
    assert r["volume"] == 48000000 and r["source"] == "tiingo"


def test_empty_and_malformed_bars_are_tolerated():
    assert parse_tiingo_json([], "aapl") == []                       # non-trading day
    assert parse_tiingo_json([{"date": "2026-07-15T00:00:00Z"}], "x") == []  # missing OHLC
    # falls back to close when adjClose absent
    d = [{"date": "2026-07-15T00:00:00Z", "open": 1, "high": 2, "low": 1,
          "close": 1.5, "volume": 10}]
    assert parse_tiingo_json(d, "x")[0]["adj_close"] == 1.5
