"""v1 data routes (auth-gated). Handlers build parameterized SQL via
`src.api.queries` and run it on the ClickHouse client dependency.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Query

from src.api import auth, catalog, queries, ratelimit
from src.api.deps import get_client, require_plan

router = APIRouter()


def _rows(client, sql: str, params: dict) -> list[tuple]:
    return client.query(sql, parameters=params).result_rows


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


@router.get("/catalog")
def catalog_route(category: str | None = None, plan: auth.Plan = Depends(require_plan)):
    items = [m for m in catalog.catalog().values()
             if category is None or m["category"] == category]
    items.sort(key=lambda m: (m["category"], m["id"]))
    return {"count": len(items), "metrics": items}


@router.get("/rank")
def rank(metric: str, desc: bool = True, limit: int = Query(50, le=500),
         plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    _require_metric(metric)
    sql, params = queries.rank(metric, limit, desc)
    rows = _rows(client, sql, params)
    return {"metric": metric, "order": "desc" if desc else "asc",
            "results": [{"rank": i + 1, "symbol": s, "value": v}
                        for i, (s, v) in enumerate(rows)]}


@router.get("/screen")
def screen(filter: list[str] = Query(default=[]), order_by: str | None = None,
           desc: bool = True, limit: int = Query(50, le=500),
           plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    filters = _parse_filters(filter)
    if not filters:
        raise HTTPException(400, "at least one filter is required, e.g. filter=roe:gte:15")
    for m, _, _ in filters:
        _require_metric(m)
    if order_by:
        _require_metric(order_by)
    sql, params, metrics = queries.screen(filters, order_by, desc, limit)
    rows = _rows(client, sql, params)
    results = [dict(zip(["symbol", *metrics], row, strict=True)) for row in rows]
    return {"filters": filter, "count": len(results), "results": results}


@router.get("/metrics/{symbol}")
def metric_series(symbol: str, metric: str, plan: auth.Plan = Depends(require_plan),
                  client=Depends(get_client)):
    sql, params = queries.metric_series(symbol, metric, since=auth.history_floor(plan))
    rows = _rows(client, sql, params)
    return {"symbol": symbol.upper(), "metric": metric,
            "points": [{"dt": str(dt), "value": v} for dt, v in rows]}


@router.get("/statements/{symbol}")
def statements(symbol: str, statement: str = "income", period: str = "quarterly",
               plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    sql, params = queries.statements(symbol, statement, period, since=auth.history_floor(plan))
    rows = _rows(client, sql, params)
    return {"symbol": symbol.upper(), "statement": statement, "period": period,
            "rows": [{"period_end": str(pe), "field": f, "value": v} for pe, f, v in rows]}


@router.get("/holders/{symbol}")
def holders(symbol: str, limit: int = Query(25, le=100),
            plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    sql, params = queries.holders(symbol, limit)
    rows = _rows(client, sql, params)
    return {"symbol": symbol.upper(),
            "holders": [{"name": n, "cik": c, "shares": s, "value": v} for n, c, s, v in rows]}


@router.get("/eod/{symbol}")
def eod(symbol: str, frm: str = Query(..., alias="from"), to: str = Query(...),
        plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    sql, params = queries.eod(symbol, frm, to, since=auth.history_floor(plan))
    rows = _rows(client, sql, params)
    return {"symbol": symbol.upper(),
            "bars": [{"dt": str(dt), "open": o, "high": h, "low": lo,
                      "close": c, "volume": vol, "adj_close": ac}
                     for dt, o, h, lo, c, vol, ac in rows]}


@router.get("/usage")
def usage(x_api_key: str = Header(None, alias="X-API-Key"),
          plan: auth.Plan = Depends(require_plan)):
    used = ratelimit.usage(auth.hash_key(x_api_key)) if x_api_key else 0
    return {"plan": plan.name, "daily_requests": plan.daily_requests,
            "used_today": used, "remaining": max(plan.daily_requests - used, 0),
            "history_years": plan.history_years}
