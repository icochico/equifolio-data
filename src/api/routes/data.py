"""v1 data routes (auth-gated). Handlers build parameterized SQL via
`src.api.queries` and run it on the ClickHouse client dependency.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from src.api import auth, queries
from src.api.deps import get_client, require_plan

router = APIRouter()


def _rows(client, sql: str, params: dict) -> list[tuple]:
    return client.query(sql, parameters=params).result_rows


@router.get("/metrics/{symbol}")
def metric_series(symbol: str, metric: str, plan: auth.Plan = Depends(require_plan),
                  client=Depends(get_client)):
    sql, params = queries.metric_series(symbol, metric)
    rows = _rows(client, sql, params)
    return {"symbol": symbol.upper(), "metric": metric,
            "points": [{"dt": str(dt), "value": v} for dt, v in rows]}


@router.get("/statements/{symbol}")
def statements(symbol: str, statement: str = "income", period: str = "quarterly",
               plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    sql, params = queries.statements(symbol, statement, period)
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
    sql, params = queries.eod(symbol, frm, to)
    rows = _rows(client, sql, params)
    return {"symbol": symbol.upper(),
            "bars": [{"dt": str(dt), "open": o, "high": h, "low": lo,
                      "close": c, "volume": vol, "adj_close": ac}
                     for dt, o, h, lo, c, vol, ac in rows]}


@router.get("/usage")
def usage(plan: auth.Plan = Depends(require_plan)):
    return {"plan": plan.name, "daily_requests": plan.daily_requests,
            "history_years": plan.history_years}
