"""What a model reads about a company, on request: internal keys only.

The one endpoint through which the platform spends on Claude and Jev. The app
calls it when a person presses "Analyze with AI" (every step) or "Compare with
AI" (`only=markets`); the results are stored and served to everyone.
"""

from fastapi import APIRouter, Depends, HTTPException, Query

from src.api import auth
from src.api.deps import get_client
from src.api.models import AiAuditRequest, AiAuditResponse, AiRefreshResponse
from src.api.routes.data import require_plan
from src.audit import displayed
from src.transform import on_demand

router = APIRouter()


@router.post("/ai/refresh/{symbol}", response_model=AiRefreshResponse)
def refresh(symbol: str, only: str | None = Query(None, description="Comma-separated steps; all when absent"),
            plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    if not plan.internal:
        raise HTTPException(403, "AI refresh is for internal keys only")
    steps = {s.strip() for s in only.split(",") if s.strip()} if only else None
    if steps and not steps <= set(on_demand.STEPS):
        raise HTTPException(422, f"only takes {', '.join(on_demand.STEPS)}")
    return on_demand.refresh(client, symbol.strip().upper(), steps)


@router.post("/ai/audit/{symbol}", response_model=AiAuditResponse)
def audit(symbol: str, body: AiAuditRequest, plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Every item the app shows about the company, checked against its filings."""
    if not plan.internal:
        raise HTTPException(403, "AI audit is for internal keys only")
    return displayed.run(client, symbol.strip().upper(), [i.model_dump() for i in body.items])
