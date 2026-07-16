"""Stooq EOD parser: maps CSV to eod_bars rows, tolerates junk."""
from __future__ import annotations

from src.ingest.stooq import is_challenge, parse_stooq_csv

CSV = """Date,Open,High,Low,Close,Volume
2026-07-14,210.0,212.5,209.1,211.8,45000000
2026-07-15,211.9,214.0,211.0,213.5,48000000
"""


def test_parses_ohlcv_into_canonical_rows():
    rows = parse_stooq_csv(CSV, "aapl")
    assert len(rows) == 2
    r = rows[1]
    assert r["symbol"] == "AAPL" and r["dt"] == "2026-07-15"
    assert r["close"] == 213.5 and r["adj_close"] == 213.5
    assert r["volume"] == 48000000 and r["source"] == "stooq"


def test_no_data_and_malformed_rows_are_skipped():
    assert parse_stooq_csv("N/D", "aapl") == []          # stooq "no data" body
    assert parse_stooq_csv("<html>throttled</html>", "aapl") == []
    partial = "Date,Open,High,Low,Close,Volume\n2026-07-15,,,,,\n"
    assert parse_stooq_csv(partial, "aapl") == []         # non-numeric -> dropped


def test_detects_anti_bot_challenge_page():
    assert is_challenge("<!DOCTYPE html><html>This site requires JavaScript")
    assert is_challenge('...fetch("/__verify",{method:"POST"})...')
    assert not is_challenge("Date,Open,High,Low,Close,Volume\n2026-07-15,1,2,3,4,5")
    assert not is_challenge("N/D")   # legit "no data", not a challenge
