"""Admin storage for the API's fair values (/v1/admin/fair-values*).

The Rust API computes and reviews fair values; findata only stores and serves them.
Every route is gated by the shared X-Admin-Token.
"""
from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query

from src.api import deps, queries
from src.api.models import FairValueDelete, FairValuePut
from src.api.routes.admin import require_admin

router = APIRouter(dependencies=[Depends(require_admin)])

MAX_SYMBOLS = 500
_COLUMNS = ["symbol", "source", "review_id", "payload", "fair_value", "upside_pct", "verdict",
            "confidence", "reliable", "model_version", "vq_score", "vq_fifth", "deleted",
            "computed_at"]


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _rfc3339(dt: datetime) -> str:
    return _utc(dt).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _item(r) -> dict:
    (symbol, source, review_id, payload, fair_value, upside, verdict, confidence, reliable,
     model_version, vq_score, vq_fifth, computed_at) = r
    return {"symbol": symbol, "source": source, "review_id": review_id, "payload": payload,
            "fair_value": fair_value, "upside_pct": upside, "verdict": verdict,
            "confidence": confidence, "reliable": bool(reliable), "model_version": model_version,
            "vq_score": vq_score, "vq_fifth": vq_fifth, "computed_at": _rfc3339(computed_at)}


@router.put("/fair-values")
def put_fair_values(body: FairValuePut, client=Depends(deps.get_client)):
    if body.rows:
        data = [[r.symbol.upper(), r.source, r.review_id, r.payload, r.fair_value, r.upside_pct,
                 r.verdict, r.confidence, int(r.reliable), r.model_version, r.vq_score,
                 r.vq_fifth, 0, _utc(r.computed_at)] for r in body.rows]
        client.insert("fair_values", data, column_names=_COLUMNS)
    return {"written": len(body.rows)}


@router.post("/fair-values/delete")
def delete_fair_values(body: FairValueDelete, client=Depends(deps.get_client)):
    """Writes a tombstone per symbol; it outranks the stored row by being newer."""
    now = datetime.now(UTC)
    symbols = sorted({s.strip().upper() for s in body.symbols if s.strip()})
    data = [[s, body.source, "", "", None, None, "", "", 0, 0, None, None, 1, now] for s in symbols]
    if data:
        client.insert("fair_values", data, column_names=_COLUMNS)
    return {"deleted": len(data)}


@router.get("/fair-values/value-quality")
def value_quality(limit: int = Query(50, ge=1, le=500), max_age_days: int = Query(7, ge=1, le=3650),
                  model_version: int = Query(..., ge=0, le=65535), client=Depends(deps.get_client)):
    sql, params = queries.value_quality(limit, max_age_days, model_version)
    items = [_item(r) for r in client.query(sql, parameters=params).result_rows]
    return {"count": len(items), "items": items}


@router.get("/fair-values")
def get_fair_values(symbols: str = Query(...),
                    source: str = Query("model", pattern="^(model|review)$"),
                    client=Depends(deps.get_client)):
    syms = list(dict.fromkeys(s.strip().upper() for s in symbols.split(",") if s.strip()))
    if not syms:
        raise HTTPException(422, "symbols is empty")
    if len(syms) > MAX_SYMBOLS:
        raise HTTPException(422, f"at most {MAX_SYMBOLS} symbols")
    sql, params = queries.fair_values(syms, source)
    return {"items": [_item(r) for r in client.query(sql, parameters=params).result_rows]}
