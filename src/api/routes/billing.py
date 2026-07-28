"""Stripe webhook endpoint. Signature-verified (not admin-gated — Stripe calls it)
so subscription events drive api_keys plans. Set STRIPE_WEBHOOK_SECRET to enable."""
from __future__ import annotations

import json
import os

from fastapi import APIRouter, Header, HTTPException, Request

from src.api import billing

router = APIRouter()


@router.post("/webhook")
async def stripe_webhook(request: Request,
                         stripe_signature: str | None = Header(None, alias="Stripe-Signature")):
    secret = os.environ.get("STRIPE_WEBHOOK_SECRET")
    if not secret:
        raise HTTPException(503, "billing disabled (set STRIPE_WEBHOOK_SECRET)")

    payload = await request.body()
    if not billing.verify_signature(payload, stripe_signature, secret):
        raise HTTPException(400, "invalid signature")
    try:
        event = json.loads(payload)
    except ValueError:
        raise HTTPException(400, "invalid payload") from None

    result = billing.apply_event(event)
    return {"received": True, **result}
