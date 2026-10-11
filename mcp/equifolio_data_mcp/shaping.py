"""Turn equifolio-data API responses into answers an agent can read.

The API is built for programs: statements arrive as one row per (period, field)
(~1,000 rows for NVIDIA's income statement), metric series run back to 2009,
and guidance carries every restatement with its evidence. Passed through as-is,
one call would fill an agent's context. Each function here keeps what answers
the question and drops nothing a reader needs to check it — every figure keeps
its period and filing date, and licensing terms pass through verbatim.

Pure functions, so they are tested without a server.
"""

from __future__ import annotations

from typing import Any

#: Longest free text kept from a filing excerpt or a company description.
TEXT_LIMIT = 400


def clip(text: str | None, limit: int = TEXT_LIMIT) -> str | None:
    if not text:
        return text
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def search_symbols(
    universe: list[dict[str, Any]], query: str, limit: int = 10
) -> list[dict[str, Any]]:
    """Rank listings against a ticker or a company name.

    An exact ticker first, then names starting with the query, then names
    containing it; stocks before funds within each, so "apple" finds the
    company before the fund families with Apple in a holding's name.
    """
    q = query.strip().upper()
    if not q:
        return []

    def rank(row: dict[str, Any]) -> tuple[int, int, int] | None:
        sym, name = row.get("symbol", "").upper(), row.get("name", "").upper()
        if sym == q:
            tier = 0
        elif name.startswith(q):
            tier = 1
        elif q in name:
            tier = 2
        elif sym.startswith(q):
            tier = 3
        else:
            return None
        return tier, 0 if row.get("asset_type") == "Stock" else 1, len(name)

    ranked = [(r, row) for row in universe if (r := rank(row)) is not None]
    ranked.sort(key=lambda x: x[0])
    return [
        {k: row.get(k, "") for k in ("symbol", "name", "exchange", "asset_type")}
        for _, row in ranked[:limit]
    ]


def pivot_statement(rows: list[dict[str, Any]], periods: int) -> list[dict[str, Any]]:
    """One record per period, newest first, at most `periods` of them.

    Each record carries its period end, the date it was filed, and every line
    item reported for it.
    """
    by_period: dict[str, dict[str, Any]] = {}
    for r in rows:
        pe = r.get("period_end")
        if not pe or r.get("field") is None:
            continue
        rec = by_period.setdefault(pe, {"period_end": pe, "filed": r.get("filed"), "items": {}})
        rec["items"][r["field"]] = r.get("value")
        # A restatement files later; the period is as of its latest filing.
        if r.get("filed") and (rec["filed"] is None or r["filed"] > rec["filed"]):
            rec["filed"] = r["filed"]
    return [by_period[k] for k in sorted(by_period, reverse=True)[: max(periods, 1)]]


def tail_series(points: list[dict[str, Any]], n: int) -> list[dict[str, Any]]:
    """The latest `n` points, oldest first, as (date, value) pairs."""
    pts = sorted((p for p in points if p.get("dt")), key=lambda p: p["dt"])
    return [{"date": p["dt"], "value": p.get("value")} for p in pts[-max(n, 1) :]]


def company_summary(profile: dict[str, Any], fundamentals: dict[str, Any] | None) -> dict[str, Any]:
    """Who the company is and its trailing-year figures, from its own filings.

    Street address and phone are dropped: nobody asks an agent for them, and
    they are the fields most likely to be mistaken for something to act on.
    """
    keep = (
        "symbol",
        "name",
        "cik",
        "exchange",
        "sector",
        "industry",
        "sic",
        "fiscal_year_end",
        "hq_city",
        "hq_state",
        "state_of_incorporation",
        "entity_type",
        "ceo",
        "ceo_title",
    )
    out: dict[str, Any] = {k: profile.get(k) for k in keep if profile.get(k) not in (None, "")}
    out["description"] = clip(profile.get("description"))
    if fundamentals:

        def figures(group: str) -> dict[str, Any]:
            return {
                k: {"value": v.get("value"), "period_end": v.get("period_end")}
                for k, v in (fundamentals.get(group) or {}).items()
            }

        # The trailing year and the year before it, so growth can be read off.
        out["trailing_year"] = figures("flows")
        out["prior_trailing_year"] = figures("prior_flows")
        out["balance_sheet"] = figures("balance")
        out["shares"] = figures("shares")
        out["latest_filing"] = fundamentals.get("latest_filed")
    return out


def guidance_summary(body: dict[str, Any], history: int = 6) -> dict[str, Any]:
    """The outlook in force, and the latest restatements before it."""

    def entry(g: dict[str, Any]) -> dict[str, Any]:
        e = {k: v for k, v in g.items() if v is not None and k not in ("evidence", "accession")}
        e["evidence"] = clip(g.get("evidence"))
        return e

    return {
        "symbol": body.get("symbol"),
        "source": body.get("source"),
        "current": [entry(g) for g in body.get("current") or []],
        "history": [entry(g) for g in (body.get("history") or [])[:history]],
    }


def feed_summary(body: dict[str, Any], limit: int) -> dict[str, Any]:
    """A discovery feed's rows, clipped, with its source and terms kept whole.

    Every top-level field except the row list passes through untouched: that
    is where a feed states its source, its method and any use restriction, and
    an agent must see those exactly as the API states them.
    """
    rows_key = next(
        (k for k, v in body.items() if isinstance(v, list) and v and isinstance(v[0], dict)), None
    )
    out = {k: v for k, v in body.items() if k != rows_key}
    if rows_key:
        rows = body[rows_key][: max(limit, 1)]
        out[rows_key] = [
            {
                k: (clip(v) if isinstance(v, str) and len(v) > TEXT_LIMIT else v)
                for k, v in r.items()
            }
            for r in rows
        ]
    return out
