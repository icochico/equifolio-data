"""Stooq EOD adapter: raw fetch + pure parse (an `eod.EodProvider`).

    https://stooq.com/q/d/l/?s=aapl.us&i=d   ->  Date,Open,High,Low,Close,Volume

Stooq returns full split/dividend-adjusted history, so `adj_close` mirrors close.
`parse_stooq_csv` is pure and fixture-tested; `_get` hits the network. Driven by
`eod.EodScraper`. NOTE: Stooq now guards this endpoint with a JS proof-of-work
page (`is_challenge`), so the adapter usually fails loudly — kept as a reference
adapter, not the default. Registered redistributable=False.
"""
from __future__ import annotations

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
