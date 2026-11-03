"""FastAPI dependencies: API-key auth + rate limiting + a ClickHouse client."""
from __future__ import annotations

import os

from fastapi import Header, HTTPException, Response

from src.api import auth, keys, ratelimit
from src.api.pool import Pool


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


def _new_client():  # pragma: no cover - needs ClickHouse
    import clickhouse_connect

    return clickhouse_connect.get_client(
        host=os.environ.get("CLICKHOUSE_HOST", "localhost"),
        port=int(os.environ.get("CLICKHOUSE_PORT", "8123")),
        username=os.environ.get("CLICKHOUSE_USER", "default"),
        password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
        database=os.environ.get("CLICKHOUSE_DB", "findata"),
        # No server session: a pooled client outlives its requests, and a query
        # that timed out client-side but still runs on the server would hold
        # the session, failing the next request with SESSION_IS_LOCKED. The API
        # keeps no session state (no SET, no temporary tables).
        autogenerate_session_id=False,
    )


# One client per concurrent request, kept between requests: a new client runs
# its own setup queries (version, timezone, system.settings) before the real
# one. 40 is anyio's default threadpool, so every worker thread keeps one.
_CH_POOL = Pool(lambda: _new_client(), max_idle=40)


def get_client():
    client = _CH_POOL.get()
    try:
        yield client
    finally:
        # A failed query leaves the HTTP client usable; urllib3 reconnects.
        _CH_POOL.put(client)


def _reset_for_tests() -> None:
    _CH_POOL.clear()


def get_pg():  # pragma: no cover - needs Postgres
    from src.db import pg

    conn = pg.connect()
    try:
        yield conn
    finally:
        conn.close()
