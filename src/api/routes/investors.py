"""/v1/investors: portfolios rebuilt from public filings (see `src.api.investors`).

13F portfolios are public domain. What they returned is computed from vendor
prices, and officials' disclosures may not be used commercially, so the routes
are for internal keys: `src.api.licensing` has the terms of each.
"""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Path, Query

from src.api import auth, licensing
from src.api import investors as q
from src.api import stock_owners
from src.api.deps import get_client, require_plan
from src.api.routes.data import _cached, _table_missing

router = APIRouter()
#: Rebuilt once a day; an hour keeps the morning's change from waiting long.
TTL = 3600
_ID = Path(pattern="^[a-z0-9-]{2,60}$")


def _allowed(plan: auth.Plan) -> None:
    for dataset in ("investor_returns", "official_disclosures"):
        if not licensing.servable_dataset(plan, dataset):
            raise HTTPException(403, licensing.dataset_refusal(dataset))


def _built(producer):
    """The answer, or a 503 before the tables' first build."""
    try:
        return producer()
    except HTTPException:
        raise
    except Exception as exc:
        if _table_missing(exc):
            raise HTTPException(503, "not built yet") from exc
        raise


@router.get("")
def overview(plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """The popular portfolios: well-known investors, funds, companies and officials."""
    _allowed(plan)
    return _cached(["investors"], lambda: _built(lambda: q.overview(client)), ttl=TTL)


@router.get("/ranking")
def ranking(horizon: str = Query("1y", pattern="^(1q|6m|ytd|1y|3y|5y)$"), universe: str = Query("all", pattern="^(all|known)$"),
            copied: bool = False, min_value: float = Query(1e9, ge=0), limit: int = Query(50, ge=1, le=200),
            plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Managers by what the US shares they reported returned."""
    _allowed(plan)
    return _cached(["investors-ranking", "dated", horizon, universe, copied, min_value, limit],
                   lambda: _built(lambda: q.ranking(client, horizon, universe, copied, min_value, limit)), ttl=TTL)


@router.get("/stock/{symbol}")
def owners(symbol: str = Path(pattern=r"^[A-Za-z0-9.\-]{1,12}$"), plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Which of the best managers and of the well-known investors own a stock."""
    _allowed(plan)
    symbol = symbol.upper()
    return _cached(["stock-owners", "5 spans", symbol], lambda: _built(lambda: stock_owners.owners(client, symbol)), ttl=TTL)


@router.get("/{ident}")
def detail(ident: str = _ID, plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """One portfolio: holdings, their history, the last quarter's trades, returns."""
    _allowed(plan)

    def producer():
        if (out := q.detail(client, ident)) is None:
            raise HTTPException(404, "no such investor")
        return out

    return _cached(["investor", ident], lambda: _built(producer), ttl=TTL)


@router.get("/{ident}/moves")
def moves(period: date, ident: str = _ID, plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """What a manager bought and sold in the quarter ending on `period`."""
    _allowed(plan)

    def producer():
        if (out := q.quarter(client, ident, period)) is None:
            raise HTTPException(404, "no filing to compare for that quarter")
        return out

    return _cached(["investor-moves", ident, str(period)], lambda: _built(producer), ttl=TTL)
