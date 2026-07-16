"""Tiingo EOD adapter: raw fetch + pure parse (an `eod.EodProvider`).

    GET https://api.tiingo.com/tiingo/daily/{ticker}/prices?startDate=&endDate=&token=
    -> [{"date":"2026-07-15T00:00:00Z","open":..,"high":..,"low":..,"close":..,
         "volume":..,"adjClose":..}, ...]

Tiingo returns raw OHLCV plus split/dividend-adjusted fields, so `adj_close` is
real (not a copy of close). The daily job requests startDate=endDate=as_of; a
missing/unknown ticker (404) is skipped, not fatal. `parse_tiingo_json` is pure
and fixture-tested; `_get` hits the network. Driven by `eod.EodScraper`.

Licensing: Tiingo's free tier is non-commercial; a paid tier is required to
redistribute these bars in the product (registered redistributable=False).
"""
from __future__ import annotations

BASE = "https://api.tiingo.com/tiingo/daily"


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

    if not token:
        raise RuntimeError("TIINGO_API_KEY not set")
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
