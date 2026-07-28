"""FastAPI app. v1 routes are mounted per dataset; auth + rate limit are
middleware. This scaffold ships /health (no auth) and the router wiring; the
data routes are filled in M3/M5.
"""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from src.api.dashboard import DASHBOARD_HTML
from src.api.routes.admin import router as admin_router
from src.api.routes.billing import router as billing_router
from src.api.routes.data import router as data_router

app = FastAPI(title="findata API", version="0.1.0")


@app.get("/health", tags=["meta"])
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/dashboard", response_class=HTMLResponse, tags=["meta"])
def dashboard() -> str:
    """Ops dashboard (HTML). Data comes from /v1/admin/stats with an admin token."""
    return DASHBOARD_HTML


# Auth-gated v1 data routes (metrics / statements / holders / eod / usage).
app.include_router(data_router, prefix="/v1", tags=["data"])
# Operator-only key management (X-Admin-Token).
app.include_router(admin_router, prefix="/v1/admin", tags=["admin"])
# Stripe billing webhook (signature-verified).
app.include_router(billing_router, prefix="/v1/billing", tags=["billing"])
