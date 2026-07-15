"""FastAPI dependencies: API-key auth + a ClickHouse client."""
from __future__ import annotations

import os

from fastapi import Header, HTTPException

from src.api import auth, keys


def require_plan(x_api_key: str | None = Header(None, alias="X-API-Key")) -> auth.Plan:
    if not x_api_key:
        raise HTTPException(status_code=401, detail="missing X-API-Key")
    plan_name = keys.lookup_plan(auth.hash_key(x_api_key))
    if plan_name is None:
        raise HTTPException(status_code=401, detail="invalid API key")
    return auth.plan_for(plan_name)


def get_client():  # pragma: no cover - needs ClickHouse
    import clickhouse_connect

    return clickhouse_connect.get_client(
        host=os.environ.get("CLICKHOUSE_HOST", "localhost"),
        port=int(os.environ.get("CLICKHOUSE_PORT", "8123")),
        username=os.environ.get("CLICKHOUSE_USER", "default"),
        password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
        database=os.environ.get("CLICKHOUSE_DB", "findata"),
    )
