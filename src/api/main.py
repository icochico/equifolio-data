"""FastAPI app: mounts the v1 data routes, the operator admin API, and the Stripe
billing webhook. Auth + per-key rate limiting are enforced as a dependency on the
data routes. See docs/api.md for the human-readable reference."""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from src.api.dashboard import DASHBOARD_HTML
from src.api.routes.admin import router as admin_router
from src.api.routes.ai_review import router as ai_review_router
from src.api.routes.billing import router as billing_router
from src.api.routes.ai import router as ai_router
from src.api.routes.data import router as data_router
from src.api.routes.discover import router as discover_router
from src.api.routes.investors import router as investors_router
from src.api.routes.news import router as news_router
from src.api.routes.macro import router as macro_router

_DESCRIPTION = """
Fundamentals, metrics, and ownership data from SEC/EDGAR filings.

**Auth** — send your key as an `X-API-Key` header on every `/v1` request.
**Rate limits** — per plan, per UTC day; responses carry `X-RateLimit-*` headers
and a `429` with `Retry-After` once exhausted.
**History window** — the `free` plan is limited to the last year; `pro` is full.

Explore below, or read `docs/api.md`. Discover available metrics at
[`/v1/catalog`](/v1/catalog).
"""

_TAGS = [
    {"name": "data", "description": "Metrics, screening, statements, ownership, prices."},
    {"name": "admin", "description": "Operator-only key management + ops (X-Admin-Token)."},
    {"name": "billing", "description": "Stripe subscription webhook."},
    {"name": "meta", "description": "Health check and the ops dashboard."},
]

from src.observability import (  # noqa: E402
    RequestIdMiddleware,
    configure_logging,
    init_sentry,
)
from src.prod_guard import enforce as _enforce_prod_config  # noqa: E402

configure_logging()
_enforce_prod_config("api")
init_sentry("api")

app = FastAPI(
    title="findata API",
    version="1.0.0",
    summary="SEC/EDGAR fundamentals, metrics, and ownership as a REST API.",
    description=_DESCRIPTION,
    openapi_tags=_TAGS,
    contact={"name": "findata", "email": "support@findata.example"},
    license_info={"name": "Proprietary"},
)


app.add_middleware(RequestIdMiddleware)


@app.get("/health", tags=["meta"])
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/dashboard", response_class=HTMLResponse, tags=["meta"])
def dashboard() -> str:
    """Ops dashboard (HTML). Data comes from /v1/admin/stats with an admin token."""
    return DASHBOARD_HTML


# Auth-gated v1 data routes (metrics / statements / holders / eod / usage).
app.include_router(data_router, prefix="/v1", tags=["data"])
# News feed: filings, macro, geo and price-derived "why it moved" (the latter withheld per plan).
app.include_router(news_router, prefix="/v1", tags=["news"])
app.include_router(macro_router, prefix="/v1", tags=["macro"])
# What a model reads about a company, on request (internal keys only).
app.include_router(ai_router, prefix="/v1", tags=["ai"])
# Market-wide feeds for the dashboard's Discovery page (SEC filings only).
app.include_router(discover_router, prefix="/v1/discover", tags=["discover"])
app.include_router(investors_router, prefix="/v1/investors", tags=["investors"])
# Operator-only key management (X-Admin-Token).
app.include_router(admin_router, prefix="/v1/admin", tags=["admin"])
# Fair values written and read by the API (X-Admin-Token).
app.include_router(ai_review_router, prefix="/v1/admin", tags=["admin"])
# Stripe billing webhook (signature-verified).
app.include_router(billing_router, prefix="/v1/billing", tags=["billing"])
