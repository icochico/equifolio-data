"""Symbol master: ticker <-> CIK <-> name/exchange from SEC's public files.

Feeds the Postgres `symbols` table and lets the whole pipeline go ticker -> CIK
(the EDGAR scrapers key on CIK). `parse_symbols` is pure and fixture-tested.
CUSIP is NOT in this file; 13F holdings carry CUSIP -> resolve via a separate
`cusip_map` (bootstrapped by name match or a licensed feed).

CLI:  python -m src.ingest.symbols
"""
from __future__ import annotations

import json

from src.ingest import sec

# Includes the exchange column (unlike company_tickers.json).
URL = "https://www.sec.gov/files/company_tickers_exchange.json"


def parse_symbols(doc: dict) -> list[dict]:
    """SEC 'fields'/'data' matrix -> rows {cik, ticker, name, exchange}."""
    fields = doc.get("fields", [])
    idx = {f: i for i, f in enumerate(fields)}
    out: list[dict] = []
    for row in doc.get("data", []):
        ticker = (row[idx["ticker"]] or "").strip().upper()
        if not ticker:
            continue
        out.append({
            "cik": int(row[idx["cik"]]),
            "ticker": ticker,
            "name": (row[idx["name"]] or "").strip(),
            "exchange": (row[idx.get("exchange", -1)] if "exchange" in idx else "") or "",
        })
    return out


def fetch_symbols() -> list[dict]:
    return parse_symbols(json.loads(sec.get_text(URL)))


if __name__ == "__main__":
    rows = fetch_symbols()
    print(f"{len(rows)} symbols")
    by_ex: dict[str, int] = {}
    for r in rows:
        by_ex[r["exchange"]] = by_ex.get(r["exchange"], 0) + 1
    for ex, n in sorted(by_ex.items(), key=lambda kv: -kv[1]):
        print(f"  {ex or '(none)':10} {n}")
    print("samples:", [(r["ticker"], r["cik"]) for r in rows[:5]])
