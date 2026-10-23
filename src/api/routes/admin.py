"""Operator-only key management, gated by a shared X-Admin-Token (ADMIN_TOKEN env).
Separate from the per-key auth so an operator can mint/list/revoke customer keys.
"""
from __future__ import annotations

import hmac
import os
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel

from src.api import auth, keys
from src.api.deps import get_client, get_pg

router = APIRouter()


def require_admin(x_admin_token: str | None = Header(None, alias="X-Admin-Token")) -> None:
    expected = os.environ.get("ADMIN_TOKEN")
    if not expected:
        raise HTTPException(503, "admin API disabled (set ADMIN_TOKEN)")
    if not x_admin_token or not hmac.compare_digest(x_admin_token, expected):
        raise HTTPException(401, "invalid admin token")


class CreateKey(BaseModel):
    email: str
    plan: str = "free"


class RevokeKey(BaseModel):
    key_hash: str


@router.post("/keys")
def create_key(body: CreateKey, _: None = Depends(require_admin)):
    if body.plan not in auth.PLANS:
        raise HTTPException(400, f"unknown plan '{body.plan}'; have {sorted(auth.PLANS)}")
    key, key_hash = auth.mint_key()
    keys.store(key_hash, body.plan, body.email)
    # the plaintext key is returned exactly once
    return {"key": key, "key_hash": key_hash, "plan": body.plan, "email": body.email}


@router.get("/keys")
def list_keys(email: str | None = None, _: None = Depends(require_admin)):
    items = keys.list_keys(email)
    return {"count": len(items), "keys": items}


@router.post("/keys/revoke")
def revoke_key(body: RevokeKey, _: None = Depends(require_admin)):
    if not keys.revoke(body.key_hash):
        raise HTTPException(404, "key not found")
    return {"revoked": body.key_hash}


@router.get("/jobs")
def jobs_status(_: None = Depends(require_admin), conn=Depends(get_pg)):
    """Per-job health: latest run + hours since last success (data freshness)."""
    from src.db import pg

    success = pg.last_success_map(conn)
    now = datetime.now(UTC)
    out = []
    for s in pg.job_status(conn):
        ls = success.get(s["job"])
        s["last_success"] = str(ls) if ls else None
        s["hours_since_success"] = (
            round((now - ls).total_seconds() / 3600, 1) if ls else None)
        out.append(s)
    return {"count": len(out), "jobs": out}


@router.get("/jobs/runs")
def job_runs(limit: int = Query(50, le=500),
            _: None = Depends(require_admin), conn=Depends(get_pg)):
    """Recent job-run log across all jobs, newest first."""
    from src.db import pg

    return {"runs": pg.recent_runs(conn, limit)}


@router.get("/stats")
def stats(_: None = Depends(require_admin), client=Depends(get_client), conn=Depends(get_pg)):
    """Aggregate platform stats for the dashboard (catalog, coverage, tables, jobs)."""
    from src.api.stats import build_stats

    return build_stats(client, conn)


@router.get("/inventory")
def inventory(_: None = Depends(require_admin), client=Depends(get_client),
              conn=Depends(get_pg)):
    """Size, coverage, freshness and licence for every table and metric.

    What the consuming dashboard needs to show provenance without anyone
    opening ClickHouse: how much we hold, how current it is, and what may be
    resold.
    """
    from src.api.inventory import build_inventory

    return build_inventory(client, conn)


@router.get("/quality")
def quality(_: None = Depends(require_admin), client=Depends(get_client)):
    """Data-quality report: out-of-range metric values + staleness."""
    from src.api.quality import build_report

    return build_report(client)


@router.get("/audit")
def audit(check: str | None = None, limit: int = 50, run_date: str | None = None,
          _: None = Depends(require_admin), client=Depends(get_client)):
    """The weekly accuracy audit (src/audit/accuracy.py). Without `check`: each
    check's findings in the latest run beside the run before. With `check`: that
    check's findings, `limit` at most."""
    from src.audit.report import findings, latest

    if check:
        return findings(client, check, limit=min(max(limit, 1), 1000), run_date=run_date)
    return latest(client, run_date=run_date)


@router.get("/health")
def pipeline_health(_: None = Depends(require_admin), conn=Depends(get_pg)):
    """Per-job health against each job's freshness SLA (the real-time poller has a
    30-minute budget; nightly jobs a day-plus). 'problems' is the actionable list."""
    from src.api.health import evaluate
    from src.db import pg
    from src.scheduler import JOBS

    return evaluate(pg.job_status(conn), pg.last_success_map(conn),
                    expected=list(JOBS))
