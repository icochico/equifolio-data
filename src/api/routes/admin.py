"""Operator-only key management, gated by a shared X-Admin-Token (ADMIN_TOKEN env).
Separate from the per-key auth so an operator can mint/list/revoke customer keys.
"""
from __future__ import annotations

import hmac
import os

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel

from src.api import auth, keys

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
