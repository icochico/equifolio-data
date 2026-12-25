"""/v1/discover: market-wide feeds from SEC filings (see `src.api.discover`).

Every dataset here is public domain, so every plan may read it.
"""
from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from src.api import auth, licensing
from src.api import discover as dq
from src.api.deps import get_client, require_plan
from src.api.routes.data import _cached, _rows

router = APIRouter()

SOURCE = "SEC EDGAR"


def _d(v) -> str:
    return "" if v is None else str(v)


def _f(v) -> float | None:
    return None if v is None else float(v)


# ------------------------------------------------------------------ insiders

class InsiderBuy(BaseModel):
    symbol: str
    name: str
    sector: str = ""
    #: Distinct insiders who bought.
    buyers: int
    value: float
    shares: float
    #: The role of the insider who bought the most.
    top_role: str = ""
    last_buy: str
    trades: int
    market_cap: float | None = None
    #: Dollars bought ÷ market cap.
    share_of_cap: float | None = None
    #: True when the purchase exceeds 5% of the company: probably a filing
    #: error or a corporate transaction, shown for review rather than ranked.
    review: bool = False


class InsiderBuysResponse(BaseModel):
    days: int
    who: str
    source: str
    companies: list[InsiderBuy]


@router.get("/insider-buys", response_model=InsiderBuysResponse)
def insider_buys(days: int = Query(30, ge=1, le=365),
                 who: str = Query("officers", pattern="^(officers|holders|all)$"),
                 min_cap: float = Query(0, ge=0), min_buyers: int = Query(1, ge=1, le=100),
                 min_value: float = Query(0, ge=0),
                 sort: str = Query("value", pattern="^(value|buyers)$"),
                 limit: int = Query(50, ge=1, le=500),
                 plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Open-market insider purchases (Form 4, code P), one row per company."""
    def producer():
        rows = _rows(client, *dq.insider_buys(days, who, min_cap, min_buyers, min_value,
                                              sort, limit))
        out = []
        for sym, name, sector, buyers, value, shares, role, last, trades, mc in rows:
            share = value / mc if mc else None
            out.append({"symbol": sym, "name": name, "sector": sector, "buyers": buyers,
                        "value": value, "shares": shares, "top_role": role,
                        "last_buy": _d(last), "trades": trades, "market_cap": _f(mc) or None,
                        "share_of_cap": share,
                        "review": bool(share is not None and share > dq.IMPLAUSIBLE_SHARE)})
        return {"days": days, "who": who, "source": SOURCE + " Form 4", "companies": out}

    return _cached(["discover-insiders", days, who, min_cap, min_buyers, min_value, sort, limit],
                   producer)


# ------------------------------------------------------------- institutions

class HolderFlow(BaseModel):
    symbol: str
    name: str
    sector: str = ""
    holders_prior: int
    holders: int
    change: int
    change_pct: float
    market_cap: float | None = None


class FilingQuarter(BaseModel):
    period_end: str
    filers: int
    #: The 13F deadline: 45 days after the quarter ends.
    due: str
    #: Filers in the newest settled quarter, to say how far along this one is.
    prior_filers: int | None = None


class HolderFlowsResponse(BaseModel):
    direction: str
    #: The two settled quarters compared.
    prior_period: str
    period: str
    #: Filers counted so far for the quarter still arriving, if any.
    arriving: FilingQuarter | None = None
    source: str
    companies: list[HolderFlow]


@router.get("/holder-flows", response_model=HolderFlowsResponse)
def holder_flows(direction: str = Query("up", pattern="^(up|down)$"),
                 min_cap: float = Query(0, ge=0), min_holders: int = Query(100, ge=1),
                 limit: int = Query(25, ge=1, le=200),
                 symbols: str | None = Query(None, description="Comma-separated, at most 200"),
                 plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Stocks gaining or losing the most 13F managers between the two newest
    settled quarters. With `symbols`, those stocks only (a portfolio's)."""
    syms = sorted({t.strip().upper() for t in symbols.split(",") if t.strip()}) if symbols else []
    if len(syms) > 200:
        raise HTTPException(422, "at most 200 symbols")

    def producer():
        rows = _rows(client, *dq.holder_flows(direction, min_cap, min_holders, limit, syms or None))
        qs = _rows(client, *dq.quarters())
        out, prior, period = [], "", ""
        for sym, name, sector, before, now, change, mc, p0, p1 in rows:
            prior, period = _d(p0), _d(p1)
            out.append({"symbol": sym, "name": name, "sector": sector,
                        "holders_prior": before, "holders": now, "change": change,
                        "change_pct": change / before * 100 if before else 0.0,
                        "market_cap": _f(mc) or None})
        arriving = None
        if qs and period and _d(qs[0][0]) > period:
            pe = qs[0][0]
            settled = next((n for q, n in qs if _d(q) == period), None)
            arriving = {"period_end": _d(pe), "filers": qs[0][1],
                        "due": _d(pe + timedelta(days=45) if isinstance(pe, date) else ""),
                        "prior_filers": settled}
        return {"direction": direction, "prior_period": prior, "period": period,
                "arriving": arriving, "source": SOURCE + " Form 13F", "companies": out}

    return _cached(["discover-flows", direction, min_cap, min_holders, limit, ",".join(syms)], producer)


class ActivistStake(BaseModel):
    symbol: str
    name: str
    sector: str = ""
    filer: str
    #: "13D" (may seek to influence the company) or "13G" (passive).
    filing_type: str
    pct: float
    shares: float | None = None
    filed: str
    event_date: str = ""
    market_cap: float | None = None


class ActivistStakesResponse(BaseModel):
    days: int
    kind: str
    source: str
    stakes: list[ActivistStake]


@router.get("/activist-stakes", response_model=ActivistStakesResponse)
def activist_stakes(days: int = Query(30, ge=1, le=365),
                    kind: str = Query("13D", pattern="^(13D|13G|all)$"),
                    min_cap: float = Query(0, ge=0), limit: int = Query(50, ge=1, le=500),
                    plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Stakes of 5% or more reported on Schedule 13D/13G, newest first."""
    def producer():
        rows = _rows(client, *dq.activist_stakes(days, kind, min_cap, limit))
        out = [{"symbol": s, "name": n, "sector": sec, "filer": filer, "filing_type": ft,
                "pct": pct, "shares": _f(sh), "filed": _d(filed), "event_date": _d(ev),
                "market_cap": _f(mc) or None}
               for s, n, sec, filer, ft, pct, sh, filed, ev, mc in rows]
        return {"days": days, "kind": kind, "source": SOURCE + " Schedule 13D/13G",
                "stakes": out}

    return _cached(["discover-activists", days, kind, min_cap, limit], producer)


# ------------------------------------------------------------------- events

class Event(BaseModel):
    symbol: str
    name: str
    sector: str = ""
    filed: str
    accepted_at: str
    items: list[str]
    #: Categories: warning, deal, leadership, financing, shareholders,
    #: earnings, other.
    types: list[str]
    url: str
    accession: str
    market_cap: float | None = None


class EventsResponse(BaseModel):
    days: int
    source: str
    events: list[Event]


@router.get("/events", response_model=EventsResponse)
def events(days: int = Query(7, ge=1, le=90), types: str | None = None,
           min_cap: float = Query(0, ge=0), limit: int = Query(100, ge=1, le=500),
           plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Material events filed on Form 8-K, newest first.

    `types` is a comma-separated list of categories. Without it, every event
    except a bare earnings release is returned; earnings have their own feed.
    """
    wanted = {t.strip() for t in types.split(",") if t.strip()} if types else None
    known = {name for name, _ in dq.EVENT_TYPES} | {"other"}
    if wanted and not wanted <= known:
        raise HTTPException(422, f"unknown event type; use any of {sorted(known)}")

    def producer():
        # Classification happens after the query, so read enough to fill
        # `limit` once the unwanted categories are dropped. A named category
        # can be rare (bankruptcies), so all the window's filings are read.
        rows = _rows(client, *dq.events(days, min_cap, 30_000 if wanted else min(limit * 8, 4000)))
        out = []
        for sym, name, sector, filed, accepted, items, url, acc, mc in rows:
            kinds = dq.classify_items(items)
            keep = (bool(wanted & set(kinds)) if wanted else kinds != ["earnings"])
            if not keep:
                continue
            out.append({"symbol": sym, "name": name, "sector": sector, "filed": _d(filed),
                        "accepted_at": _d(accepted), "items": dq.split_items(items),
                        "types": kinds, "url": url, "accession": acc,
                        "market_cap": _f(mc) or None})
            if len(out) >= limit:
                break
        return {"days": days, "source": SOURCE + " Form 8-K", "events": out}

    return _cached(["discover-events", days, types or "", min_cap, limit], producer)


class Deal(BaseModel):
    symbol: str
    name: str
    filed: str
    #: 8-K item: 1.01 agreement, 2.01 completed, 3.02 unregistered share issue.
    item: str
    status: str
    #: This company's side: acquirer, target or seller.
    role: str
    counterparty: str = ""
    cash: float | None = None
    consideration: float | None = None
    per_share: float | None = None
    url: str
    accession: str
    market_cap: float | None = None


class DealsResponse(BaseModel):
    days: int
    source: str
    deals: list[Deal]


@router.get("/deals", response_model=DealsResponse)
def deals(days: int = Query(30, ge=1, le=365), min_cap: float = Query(0, ge=0),
          limit: int = Query(50, ge=1, le=500),
          plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Acquisitions, mergers and disposals disclosed on Form 8-K, newest first."""
    def producer():
        rows = _rows(client, *dq.deals(days, min_cap, limit))
        out = [{"symbol": s, "name": n, "filed": _d(filed), "item": item, "status": status,
                "role": role, "counterparty": cp, "cash": _f(cash),
                "consideration": _f(cons), "per_share": _f(ps), "url": url,
                "accession": acc, "market_cap": _f(mc) or None}
               for s, n, filed, item, status, role, cp, cash, cons, ps, url, acc, mc in rows]
        return {"days": days, "source": SOURCE + " Form 8-K", "deals": out}

    return _cached(["discover-deals", days, min_cap, limit], producer)


class Dilution(BaseModel):
    symbol: str
    name: str
    sector: str = ""
    filed: str
    #: common_stock, at_the_market, convertible or warrants.
    kind: str
    #: Jev's confidence in `kind`, 0-1.
    confidence: float
    #: What the filing announces, in its own words (never generated).
    headline: str = ""
    #: 0 administrative .. 4 major event, as Jev judged it.
    relevance: float
    url: str
    accession: str
    market_cap: float | None = None


class DilutionResponse(BaseModel):
    days: int
    source: str
    #: How the filings were picked: the rows are a model's reading of them.
    method: str
    #: The condition attached to reselling these rows (licensing.USE_RESTRICTED).
    use_restriction: str | None = None
    filings: list[Dilution]


@router.get("/dilution", response_model=DilutionResponse)
def dilution(days: int = Query(30, ge=1, le=90), kinds: str | None = None,
             min_cap: float = Query(0, ge=0),
             min_confidence: float = Query(0.5, ge=0, le=1),
             limit: int = Query(50, ge=1, le=500),
             plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """New shares, ATM programs, convertibles and warrants, from Form 8-K.

    `kinds` is a comma-separated subset of common_stock, at_the_market,
    convertible, warrants; all of them by default.
    """
    wanted = [k.strip() for k in kinds.split(",") if k.strip()] if kinds else list(dq.DILUTIVE)
    if not set(wanted) <= set(dq.DILUTIVE):
        raise HTTPException(422, f"unknown kind; use any of {list(dq.DILUTIVE)}")

    def producer():
        rows = _rows(client, *dq.dilution(days, min_cap, wanted, min_confidence, limit))
        out = [{"symbol": s, "name": n, "sector": sec or "", "filed": _d(filed), "kind": kind,
                "confidence": round(float(conf), 3), "headline": head or "",
                "relevance": round(float(rel), 2), "url": dq.filing_url(cik, acc),
                "accession": acc, "market_cap": _f(mc) or None}
               for s, n, sec, filed, kind, conf, head, rel, cik, acc, mc in rows]
        return {"days": days, "source": SOURCE + " Form 8-K",
                "method": "Filings classified by TypeSafe Jev; headlines are the filings' "
                          "own words",
                "use_restriction": licensing.use_restriction("eightk_classifications"),
                "filings": out}

    return _cached(["discover-dilution", days, ",".join(wanted), min_cap, min_confidence,
                    limit], producer)


# ----------------------------------------------------------------- earnings

class GuidanceChange(BaseModel):
    symbol: str
    name: str
    metric: str
    basis: str = ""
    #: "year" or "quarter".
    scope: str = ""
    fiscal_year: int
    fiscal_quarter: int = 0
    unit: str = ""
    low: float | None = None
    high: float | None = None
    prior_low: float | None = None
    prior_high: float | None = None
    #: raised, lowered or maintained (range midpoints compared).
    direction: str
    filed: str
    url: str


class GuidanceChangesResponse(BaseModel):
    days: int
    source: str
    changes: list[GuidanceChange]


@router.get("/guidance-changes", response_model=GuidanceChangesResponse)
def guidance_changes(days: int = Query(30, ge=1, le=365),
                     limit: int = Query(50, ge=1, le=500),
                     plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Company outlooks that restate a prior range, newest first."""
    def producer():
        rows = _rows(client, *dq.guidance_changes(days, limit))
        out = [{"symbol": s, "name": n, "metric": metric, "basis": basis, "scope": scope,
                "fiscal_year": fy, "fiscal_quarter": fq, "unit": unit, "low": _f(lo),
                "high": _f(hi), "prior_low": _f(plo), "prior_high": _f(phi),
                "direction": dq.guidance_direction(lo, hi, plo, phi),
                "filed": _d(filed), "url": url}
               for s, n, metric, basis, scope, fy, fq, unit, lo, hi, plo, phi, filed, url
               in rows]
        return {"days": days, "source": SOURCE + " Form 8-K (EX-99)", "changes": out}

    return _cached(["discover-guidance", days, limit], producer)


class Release(BaseModel):
    symbol: str
    name: str
    fiscal_period: str = ""
    period_end: str
    released_at: str
    #: bmo, dmh or amc (US Eastern).
    session: str = ""
    form: str = ""
    url: str
    market_cap: float | None = None


class ReleasesResponse(BaseModel):
    days: int
    source: str
    releases: list[Release]


@router.get("/recent-releases", response_model=ReleasesResponse)
def recent_releases(days: int = Query(7, ge=1, le=90), min_cap: float = Query(0, ge=0),
                    limit: int = Query(50, ge=1, le=500),
                    plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Earnings results filed in the last `days` days, newest first."""
    def producer():
        rows = _rows(client, *dq.recent_releases(days, min_cap, limit))
        out = [{"symbol": s, "name": n, "fiscal_period": fp, "period_end": _d(pe),
                "released_at": _d(at), "session": ses, "form": form,
                "url": dq.filing_url(cik, acc), "market_cap": _f(mc) or None}
               for s, n, fp, pe, at, ses, form, acc, cik, mc in rows]
        return {"days": days, "source": SOURCE + " Form 8-K / 10-Q / 10-K", "releases": out}

    return _cached(["discover-releases", days, min_cap, limit], producer)


# ------------------------------------------------------------------ screener

#: Discovery is resellable for every plan, so a screen never uses the metrics
#: computed from vendor prices (`licensing.VENDOR_METRIC_CATEGORIES`), not
#: even for the internal key.
VENDOR_CATEGORIES = licensing.VENDOR_METRIC_CATEGORIES


def _screenable() -> dict[str, dict]:
    from src.api import catalog

    return {k: m for k, m in catalog.catalog().items()
            if m["category"] not in VENDOR_CATEGORIES}

class ScreenMetric(BaseModel):
    id: str
    name: str
    unit: str
    category: str


class ScreenRow(BaseModel):
    symbol: str
    name: str
    sector: str = ""
    #: The issuer, so a caller can tell a company's other share classes apart.
    cik: int | None = None
    #: Latest value per metric id; null where the company reports none.
    values: dict[str, float | None]


class ScreenResponse(BaseModel):
    filters: list[str]
    order_by: str
    desc: bool
    #: Companies passing, before `limit`.
    total: int
    metrics: list[ScreenMetric]
    source: str
    results: list[ScreenRow]


@router.get("/screen", response_model=ScreenResponse)
def screen(filter: list[str] = Query(default=[]), order_by: str | None = None,
           desc: bool = True, columns: str = "", min_cap: float = Query(0, ge=0),
           sector: str | None = None, limit: int = Query(50, ge=1, le=500),
           offset: int = Query(0, ge=0), resellable: bool = Query(False),
           plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Companies passing every `metric:op:value` filter, one row per company,
    current filers only. Every metric is computed from SEC filings.

    `resellable=true` answers as a customer key would: the sellable edition
    calls with the app's internal key, as `news.market_news` documents."""
    from src.api.routes.data import _parse_filters

    filters = _parse_filters(filter)
    if not filters:
        raise HTTPException(400, "at least one filter is required, e.g. filter=roe:gte:15")
    cols = [c.strip() for c in columns.split(",") if c.strip()]
    order = order_by or filters[0][0]
    known = _screenable()
    for m in [f[0] for f in filters] + cols + [order]:
        if m not in known:
            raise HTTPException(400, f"unknown or non-screenable metric '{m}'")
    if len(cols) > 12:
        raise HTTPException(400, "at most 12 columns")
    no_daily = licensing.daily_grid_withheld(None if resellable else plan)

    def producer():
        sql, params, metrics = dq.screen(filters, cols, order, desc, min_cap, sector or None,
                                         limit, offset, no_daily=no_daily)
        rows = _rows(client, sql, params)
        results = [{"symbol": r[0], "name": r[1], "sector": r[2], "cik": r[3],
                    "values": dict(zip(metrics, r[5:], strict=True))} for r in rows]
        meta = [{"id": m, "name": known[m]["name"], "unit": known[m]["unit"],
                 "category": known[m]["category"]} for m in metrics]
        return {"filters": filter, "order_by": order, "desc": desc,
                "total": rows[0][4] if rows else 0, "metrics": meta,
                "source": SOURCE + " 10-K / 10-Q", "results": results}

    return _cached(["discover-screen", tuple(filter), order, desc, tuple(cols), min_cap,
                    sector or "", limit, offset, no_daily], producer)


class ScreenOptions(BaseModel):
    metrics: list[ScreenMetric]
    #: Sector names with the number of companies in each.
    sectors: list[tuple[str, int]]


@router.get("/screen-options", response_model=ScreenOptions)
def screen_options(plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """What a screen can filter on: every filing-based metric, and the sectors."""
    def producer():
        metrics = sorted(({"id": m["id"], "name": m["name"], "unit": m["unit"],
                           "category": m["category"]} for m in _screenable().values()),
                         key=lambda m: (m["category"], m["name"]))
        secs = [(s, n) for s, n in _rows(client, *dq.sectors()) if s != "Unknown"]
        return {"metrics": metrics, "sectors": secs}

    return _cached(["discover-screen-options"], producer)
