"""FastAPI app. v1 routes are mounted per dataset; auth + rate limit are
middleware. This scaffold ships /health (no auth) and the router wiring; the
data routes are filled in M3/M5.
"""
from __future__ import annotations

from fastapi import FastAPI

app = FastAPI(title="findata API", version="0.1.0")


@app.get("/health", tags=["meta"])
def health() -> dict[str, str]:
    return {"status": "ok"}


# Data routers (prices, fundamentals, metrics, holders, ...) are added in M3/M5:
#   from src.api.routes import prices, metrics
#   app.include_router(prices.router, prefix="/v1")
