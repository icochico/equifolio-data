"""Symbol master: ticker <-> CIK <-> name/exchange from SEC's public files.

Feeds the Postgres `symbols` table and lets the whole pipeline go ticker -> CIK
(the EDGAR scrapers key on CIK). `parse_symbols` is pure and fixture-tested.
CUSIP is NOT in this file; 13F holdings carry CUSIP -> resolve via a separate
`cusip_map` (bootstrapped by name match or a licensed feed).

CLI:  python -m src.ingest.symbols
"""
from __future__ import annotations

import json
import re
import urllib.request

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


#: The exchanges' own symbol directories (Nasdaq Trader, free, rebuilt nightly):
#: every security trading on Nasdaq, NYSE, NYSE American, NYSE Arca and Cboe.
#: SEC's ticker files add a new fund series or listing weeks late, so the EOD
#: ingest missed ~150 trading symbols — mostly 2026's single-stock leveraged
#: ETFs — for over a month.
EXCHANGE_DIRECTORIES = (
    "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt",
    "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt",
)

_PLAIN = re.compile(r"[A-Z]{1,5}(\.[A-Z])?")
_NOT_A_SHARE = re.compile(r"\b(warrants?|rights?|units?)\b", re.I)


def parse_symbol_directory(text: str) -> list[str]:
    """Tickers from one pipe-delimited directory, in this platform's form.

    Kept: shares and ETFs, test issues dropped. Warrants, rights and SPAC
    units are left out, and so are preferreds and when-issued lines (`$`, `=`,
    `+` in the symbol), whose notation differs between venues. A class suffix
    takes the dash the rest of the platform uses: BRK.B -> BRK-B.
    """
    lines = text.splitlines()
    if not lines:
        return []
    header = lines[0].split("|")
    out = []
    for line in lines[1:]:
        if line.startswith("File Creation Time"):
            continue
        row = dict(zip(header, line.split("|")))
        sym = (row.get("Symbol") or row.get("ACT Symbol") or "").strip()
        if row.get("Test Issue") != "N" or not _PLAIN.fullmatch(sym):
            continue
        name = row.get("Security Name", "")
        # An MLP's or trust's "Common Units" are its common equity.
        if _NOT_A_SHARE.search(name.lower().replace("common unit", "")):
            continue
        out.append(sym.replace(".", "-"))
    return out


def fetch_exchange_listed(timeout: float = 30) -> list[str]:
    """Every share and ETF the exchanges list today (see EXCHANGE_DIRECTORIES)."""
    out: list[str] = []
    for url in EXCHANGE_DIRECTORIES:
        req = urllib.request.Request(url, headers={"User-Agent": "equifolio-data"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            out += parse_symbol_directory(resp.read().decode("utf-8", errors="replace"))
    return out


if __name__ == "__main__":
    rows = fetch_symbols()
    print(f"{len(rows)} symbols")
    by_ex: dict[str, int] = {}
    for r in rows:
        by_ex[r["exchange"]] = by_ex.get(r["exchange"], 0) + 1
    for ex, n in sorted(by_ex.items(), key=lambda kv: -kv[1]):
        print(f"  {ex or '(none)':10} {n}")
    print("samples:", [(r["ticker"], r["cik"]) for r in rows[:5]])
