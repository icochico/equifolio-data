"""FastAPI dependencies: API-key auth + rate limiting + a ClickHouse client."""
from __future__ import annotations

import os

from fastapi import Header, HTTPException, Response

from src.api import auth, keys, ratelimit


def require_plan(response: Response,
                 x_api_key: str | None = Header(None, alias="X-API-Key")) -> auth.Plan:
    if not x_api_key:
        raise HTTPException(status_code=401, detail="missing X-API-Key")
    key_hash = auth.hash_key(x_api_key)
    plan_name = keys.lookup_plan(key_hash)
    if plan_name is None:
        raise HTTPException(status_code=401, detail="invalid API key")
    plan = auth.plan_for(plan_name)

    allowed, count = ratelimit.hit(key_hash, plan.daily_requests)
    response.headers["X-RateLimit-Limit"] = str(plan.daily_requests)
    response.headers["X-RateLimit-Remaining"] = str(max(plan.daily_requests - count, 0))
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail=f"daily request limit reached ({plan.daily_requests}/day)",
            headers={"X-RateLimit-Limit": str(plan.daily_requests),
                     "X-RateLimit-Remaining": "0", "Retry-After": "86400"},
        )
    return plan


def get_client():  # pragma: no cover - needs ClickHouse
    import clickhouse_connect

    return clickhouse_connect.get_client(
        host=os.environ.get("CLICKHOUSE_HOST", "localhost"),
        port=int(os.environ.get("CLICKHOUSE_PORT", "8123")),
        username=os.environ.get("CLICKHOUSE_USER", "default"),
        password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
        database=os.environ.get("CLICKHOUSE_DB", "findata"),
    )


def get_pg():  # pragma: no cover - needs Postgres
    from src.db import pg

    conn = pg.connect()
    try:
        yield conn
    finally:
        conn.close()
