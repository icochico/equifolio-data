"""The growth breakdown behind the Growth card: how much revenue grew in the
latest fiscal year, how much the company spent buying businesses, and organic
growth where a filing states it (spec: equifolio-api
docs/superpowers/specs/2026-10-17-growth-breakdown-design.md).

Nothing is estimated. A figure no filing gives is null, and the reader writes
no line for it."""
from __future__ import annotations

from datetime import date, timedelta

#: The prior year ends this many days before the latest (52/53-week years included).
PRIOR_DAYS = (330, 400)
#: A pro forma figure further than this factor from filed revenue is a misread scale.
PF_BAND = 3.0
#: A pro forma year matches the filed year within this many days.
SAME_YEAR_DAYS = 10
#: A stated organic figure filed more than this long before the fiscal year end is stale.
ORGANIC_MAX_AGE = timedelta(days=365)
#: A newest annual revenue older than this (18 months) describes a lapsed year, not the latest.
STALE_DAYS = 548


def _today() -> date:
    """The clock, a seam so tests can freeze it."""
    return date.today()


def _d(x) -> date:
    return x if isinstance(x, date) else date.fromisoformat(str(x))


def _empty(symbol: str) -> dict:
    return {"symbol": symbol, "fy_end": None, "prior_fy_end": None, "revenue": None,
            "prior_revenue": None, "reported_growth": None, "acquisitions": None,
            "acquisition_intensity": None, "pro_forma": None, "stated_organic": None}


def assemble(symbol: str, annual: list[tuple], pro_forma: list[tuple], organic: list[tuple],
             today: date | None = None) -> dict:
    """annual: (field, period_end, value, cik) for revenue and acquisitions;
    pro_forma: (accession, filed, fy_end, pf_current, pf_prior), newest first;
    organic: (accession, filed, period_end, period_type, value_pct, words, url), newest first."""
    out = _empty(symbol)
    rev = {_d(e): float(v) for f, e, v, *_ in annual if f == "revenue" and v is not None}
    acq = {_d(e): float(v) for f, e, v, *_ in annual if f == "acquisitions" and v is not None}
    if not rev:
        return out
    fy = max(rev)
    if (today or _today()) - fy > timedelta(days=STALE_DAYS):
        return out
    out["fy_end"], out["revenue"] = fy.isoformat(), rev[fy]
    priors = [e for e in rev if PRIOR_DAYS[0] <= (fy - e).days <= PRIOR_DAYS[1]]
    py = max(priors) if priors else None
    base = None
    if py is not None:
        out["prior_fy_end"], out["prior_revenue"] = py.isoformat(), rev[py]
        base = rev[py] if rev[py] > 0 else None
    if base:
        out["reported_growth"] = rev[fy] / base - 1
    a = acq.get(fy)
    if a is not None and a >= 0:
        out["acquisitions"] = a
        if base:
            out["acquisition_intensity"] = a / base

    for acc, filed, end, cur, pri in pro_forma:
        if abs((_d(end) - fy).days) > SAME_YEAR_DAYS or not (cur > 0 and pri > 0 and rev[fy] > 0):
            continue
        if not 1 / PF_BAND <= cur / rev[fy] <= PF_BAND:
            continue
        out["pro_forma"] = {"growth": cur / pri - 1, "current": float(cur), "prior": float(pri),
                            "accession": acc, "filed": str(filed)}
        break

    # The figure must describe a period inside the card's fiscal year: a release
    # filed early in the year about the prior year's fourth quarter is not one.
    floor = py if py is not None else fy - ORGANIC_MAX_AGE
    fresh = [r for r in organic if _d(r[1]) >= fy - ORGANIC_MAX_AGE and _d(r[2]) > floor]
    if fresh:
        newest = max(_d(r[1]) for r in fresh)
        same = [r for r in fresh if _d(r[1]) == newest]
        # A fourth-quarter release states the quarter and the year: the year is
        # the period the card's other lines describe.
        same.sort(key=lambda r: r[3] != "annual")
        acc, filed, end, ptype, pct, words, url = same[0]
        out["stated_organic"] = {"growth": pct / 100, "value_pct": pct, "period_end": str(end),
                                 "period_type": ptype, "words": words, "accession": acc,
                                 "filed": str(filed), "url": url}
    return out
