"""v1 data routes (auth-gated). Handlers build parameterized SQL via
`src.api.queries` and run it on the ClickHouse client dependency.
"""
from __future__ import annotations

import math

from fastapi import APIRouter, Depends, Header, HTTPException, Query

from src.api import auth, cache, catalog, models, queries, ratelimit
from src.api.deps import get_client, require_plan

router = APIRouter()


def _clean(v):
    # NaN/Inf aren't JSON-compliant; surface them as null
    return None if isinstance(v, float) and not math.isfinite(v) else v


def _rows(client, sql: str, params: dict) -> list[tuple]:
    return [tuple(_clean(v) for v in row)
            for row in client.query(sql, parameters=params).result_rows]


def _cached(parts: list, producer):
    """Return a cached JSON response for `parts`, or run `producer` and cache it."""
    key = cache.make_key(*parts)
    hit = cache.get(key)
    if hit is not None:
        return hit
    result = producer()
    cache.set(key, result)
    return result


def _require_metric(metric: str) -> None:
    if metric not in catalog.metric_ids():
        raise HTTPException(400, f"unknown metric '{metric}'")


def _parse_filters(exprs: list[str]) -> list[tuple[str, str, float]]:
    out: list[tuple[str, str, float]] = []
    for e in exprs:
        parts = e.split(":")
        if len(parts) != 3 or parts[1] not in queries.SCREEN_OPS:
            raise HTTPException(
                400, f"bad filter '{e}'; use metric:op:value, op in {sorted(queries.SCREEN_OPS)}")
        try:
            out.append((parts[0], parts[1], float(parts[2])))
        except ValueError:
            raise HTTPException(400, f"bad numeric value in filter '{e}'") from None
    return out


@router.get("/catalog", response_model=models.CatalogResponse)
def catalog_route(category: str | None = None, plan: auth.Plan = Depends(require_plan)):
    items = [m for m in catalog.catalog().values()
             if category is None or m["category"] == category]
    items.sort(key=lambda m: (m["category"], m["id"]))
    return {"count": len(items), "metrics": items}


@router.get("/rank", response_model=models.RankResponse)
def rank(metric: str, desc: bool = True, limit: int = Query(50, le=500),
         offset: int = Query(0, ge=0),
         plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    _require_metric(metric)

    def producer():
        sql, params = queries.rank(metric, limit, offset, desc)
        rows = _rows(client, sql, params)
        return {"metric": metric, "order": "desc" if desc else "asc",
                "limit": limit, "offset": offset,
                "results": [{"rank": offset + i + 1, "symbol": s, "value": v}
                            for i, (s, v) in enumerate(rows)]}

    return _cached(["rank", metric, desc, limit, offset], producer)


@router.get("/screen", response_model=models.ScreenResponse)
def screen(filter: list[str] = Query(default=[]), order_by: str | None = None,
           desc: bool = True, limit: int = Query(50, le=500), offset: int = Query(0, ge=0),
           plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    filters = _parse_filters(filter)
    if not filters:
        raise HTTPException(400, "at least one filter is required, e.g. filter=roe:gte:15")
    for m, _, _ in filters:
        _require_metric(m)
    if order_by:
        _require_metric(order_by)

    def producer():
        sql, params, metrics = queries.screen(filters, order_by, desc, limit, offset)
        rows = _rows(client, sql, params)
        results = [dict(zip(["symbol", *metrics], row, strict=True)) for row in rows]
        return {"filters": filter, "limit": limit, "offset": offset,
                "count": len(results), "results": results}

    return _cached(["screen", tuple(sorted(filter)), order_by, desc, limit, offset], producer)


@router.get("/compare", response_model=models.CompareResponse)
def compare(symbols: str, metrics: str, plan: auth.Plan = Depends(require_plan),
            client=Depends(get_client)):
    syms = [s.strip().upper() for s in symbols.split(",") if s.strip()]
    mets = [m.strip() for m in metrics.split(",") if m.strip()]
    if not syms or not mets:
        raise HTTPException(400, "both symbols and metrics are required (comma-separated)")
    if len(syms) > 50 or len(mets) > 50:
        raise HTTPException(400, "max 50 symbols and 50 metrics per request")
    for m in mets:
        _require_metric(m)

    def producer():
        sql, params = queries.compare(syms, mets)
        rows = _rows(client, sql, params)
        matrix: dict[str, dict] = {s: {} for s in syms}
        for sym, metric, v in rows:
            matrix.setdefault(sym, {})[metric] = v
        data = [{"symbol": s, **{m: matrix.get(s, {}).get(m) for m in mets}} for s in syms]
        return {"symbols": syms, "metrics": mets, "data": data}

    return _cached(["compare", tuple(syms), tuple(mets)], producer)


@router.get("/explain/{symbol}", response_model=models.ExplainResponse)
def explain(symbol: str, metric: str, plan: auth.Plan = Depends(require_plan),
            client=Depends(get_client)):
    """Trace a metric value back to the filing it came from: the formula, the
    standardized facts that fed it, each fact's source us-gaap tag, the period it
    covers, and when it was filed with the SEC."""
    _require_metric(metric)
    from src.api import lineage

    sql, params = queries.latest_metric_value(symbol, metric)
    rows = _rows(client, sql, params)
    value_row = rows[0] if rows else None

    facts = lineage.fact_inputs(metric)
    fact_rows: list[tuple] = []
    if facts:
        as_of = str(value_row[0]) if value_row else None
        fsql, fparams = queries.fact_provenance(symbol, facts, as_of)
        fact_rows = _rows(client, fsql, fparams)
    return lineage.build_explanation(symbol, metric, value_row, fact_rows)


@router.get("/metrics/{symbol}", response_model=models.MetricSeriesResponse)
def metric_series(symbol: str, metric: str, plan: auth.Plan = Depends(require_plan),
                  client=Depends(get_client)):
    sql, params = queries.metric_series(symbol, metric, since=auth.history_floor(plan))
    rows = _rows(client, sql, params)
    return {"symbol": symbol.upper(), "metric": metric,
            "points": [{"dt": str(dt), "value": v} for dt, v in rows]}


@router.get("/statements/{symbol}", response_model=models.StatementsResponse)
def statements(symbol: str, statement: str = "income", period: str = "quarterly",
               plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    sql, params = queries.statements(symbol, statement, period, since=auth.history_floor(plan))
    rows = _rows(client, sql, params)
    return {"symbol": symbol.upper(), "statement": statement, "period": period,
            "rows": [{"period_end": str(pe), "field": f, "value": v} for pe, f, v in rows]}


@router.get("/holders/{symbol}", response_model=models.HoldersResponse)
def holders(symbol: str, limit: int = Query(25, le=100),
            plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    sql, params = queries.holders(symbol, limit)
    rows = _rows(client, sql, params)
    return {"symbol": symbol.upper(),
            "holders": [{"name": n, "cik": c, "shares": s, "value": v} for n, c, s, v in rows]}


@router.get("/eod/{symbol}", response_model=models.EodResponse)
def eod(symbol: str, frm: str = Query(..., alias="from"), to: str = Query(...),
        plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    sql, params = queries.eod(symbol, frm, to, since=auth.history_floor(plan))
    rows = _rows(client, sql, params)
    return {"symbol": symbol.upper(),
            "bars": [{"dt": str(dt), "open": o, "high": h, "low": lo,
                      "close": c, "volume": vol, "adj_close": ac}
                     for dt, o, h, lo, c, vol, ac in rows]}


@router.get("/usage", response_model=models.UsageResponse)
def usage(x_api_key: str = Header(None, alias="X-API-Key"),
          plan: auth.Plan = Depends(require_plan)):
    used = ratelimit.usage(auth.hash_key(x_api_key)) if x_api_key else 0
    return {"plan": plan.name, "daily_requests": plan.daily_requests,
            "used_today": used, "remaining": max(plan.daily_requests - used, 0),
            "history_years": plan.history_years}


@router.get("/research/{symbol}", response_model=models.ResearchResponse)
def research(symbol: str, plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Market categories a company is named a Leader in, by year.

    Curated dataset — no analyst firm publishes an API — so coverage is limited
    to companies whose sources have been registered and reviewed. An unknown
    symbol returns an empty series rather than an error.
    """
    sym = symbol.strip().upper()

    def producer():
        from src.transform.analyst_extract import Placement
        from src.transform.analyst_normalize import summarize

        sql = (
            "SELECT firm, report_type, category, year, tier, region, is_leader "
            "FROM analyst_placements WHERE symbol = %(symbol)s"
        )
        rows = _rows(client, sql, {"symbol": sym})
        placements = [
            Placement(
                firm=f, report_type=rt, category=c, category_raw=c, year=int(y), tier=t,
                region=rg, is_leader=bool(lead), in_scope=True, confidence=1.0, evidence="",
            )
            for f, rt, c, y, t, rg, lead in rows
        ]
        return summarize(sym, placements).to_dict()

    return _cached(["research", sym], producer)


@router.get("/profile/{symbol}", response_model=models.ProfileResponse)
def profile(symbol: str, plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Sector, industry, exchange and fiscal year-end for one symbol.

    Sourced from the company's own SEC submissions, so it agrees with the
    filings the rest of this API is built from. An unknown symbol returns an
    empty profile rather than an error.
    """
    sym = symbol.strip().upper()

    def producer():
        sql = ("SELECT symbol, cik, name, sic, industry, sector, exchange, fiscal_year_end "
               "FROM company_profiles WHERE symbol = %(symbol)s LIMIT 1")
        rows = _rows(client, sql, {"symbol": sym})
        if not rows:
            return models.ProfileResponse(symbol=sym).model_dump()
        # _rows yields positional tuples, matching the SELECT above.
        symbol, cik, name, sic, industry, sector, exchange, fy_end = rows[0]
        return models.ProfileResponse(
            symbol=symbol, cik=cik, name=name, sic=sic, industry=industry,
            sector=sector, exchange=exchange, fiscal_year_end=fy_end,
        ).model_dump()

    return _cached(["profile", sym], producer)
