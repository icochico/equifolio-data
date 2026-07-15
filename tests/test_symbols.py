"""Symbol-master parser (SEC fields/data matrix)."""
from __future__ import annotations

from src.ingest.symbols import parse_symbols

DOC = {
    "fields": ["cik", "name", "ticker", "exchange"],
    "data": [
        [320193, "Apple Inc.", "AAPL", "Nasdaq"],
        [789019, "MICROSOFT CORP", "msft", "Nasdaq"],
        [1, "No Ticker Co", "", "NYSE"],  # dropped (no ticker)
    ],
}


def test_parses_and_uppercases_ticker() -> None:
    rows = parse_symbols(DOC)
    assert len(rows) == 2  # blank-ticker row dropped
    aapl = next(r for r in rows if r["ticker"] == "AAPL")
    assert aapl["cik"] == 320193
    assert aapl["exchange"] == "Nasdaq"
    msft = next(r for r in rows if r["cik"] == 789019)
    assert msft["ticker"] == "MSFT"  # normalized to upper
