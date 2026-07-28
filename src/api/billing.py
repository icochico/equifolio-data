"""Stripe billing: verify webhook signatures and map subscription lifecycle
events onto the existing api_keys plans.

No checkout code is required — configure a Stripe Payment Link per plan (set
`metadata.plan` and collect the customer email); Stripe then drives everything
through the webhook:
  checkout.session.completed      -> upgrade the email's keys + link the customer
  customer.subscription.updated   -> set plan from the subscribed price
  customer.subscription.deleted   -> downgrade the customer's keys to free

Signature check follows Stripe's scheme (HMAC-SHA256 over "timestamp.payload"),
so a forged webhook can't change anyone's plan.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import time

from src.api import auth, keys

FREE = "free"


def price_plan_map() -> dict[str, str]:
    """Stripe price id -> plan name, from STRIPE_PRICE_<PLAN> env vars.
    e.g. STRIPE_PRICE_PRO=price_123 -> {'price_123': 'pro'}."""
    out: dict[str, str] = {}
    for plan in auth.PLANS:
        pid = os.environ.get(f"STRIPE_PRICE_{plan.upper()}")
        if pid:
            out[pid] = plan
    return out


def verify_signature(payload: bytes, sig_header: str | None, secret: str,
                     tolerance: int = 300, now: int | None = None) -> bool:
    """Verify a Stripe-Signature header (t=<ts>,v1=<hmac>,...)."""
    if not sig_header or not secret:
        return False
    parts = dict(p.split("=", 1) for p in sig_header.split(",") if "=" in p)
    ts, v1 = parts.get("t"), parts.get("v1")
    if not ts or not v1:
        return False
    now = now if now is not None else int(time.time())
    try:
        if abs(now - int(ts)) > tolerance:
            return False
    except ValueError:
        return False
    signed = f"{ts}.".encode() + payload
    expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, v1)


def _sub_plan(obj: dict, prices: dict[str, str]) -> str | None:
    for item in obj.get("items", {}).get("data", []):
        plan = prices.get(item.get("price", {}).get("id"))
        if plan:
            return plan
    return None


def apply_event(event: dict, prices: dict[str, str] | None = None) -> dict:
    """Apply a (already signature-verified) Stripe event to the key store."""
    prices = prices if prices is not None else price_plan_map()
    etype = event.get("type", "")
    obj = event.get("data", {}).get("object", {})

    if etype == "checkout.session.completed":
        email = obj.get("customer_email") or obj.get("customer_details", {}).get("email")
        plan = obj.get("metadata", {}).get("plan")
        if plan and plan not in auth.PLANS:
            plan = None
        customer = obj.get("customer")
        if email and plan:
            n = keys.set_plan_by_email(email, plan, customer_id=customer)
            return {"action": "upgrade", "email": email, "plan": plan, "keys_updated": n}
        return {"action": "ignored", "reason": "missing email/plan"}

    if etype in ("customer.subscription.updated", "customer.subscription.created"):
        customer, plan = obj.get("customer"), _sub_plan(obj, prices)
        if customer and plan:
            n = keys.set_plan_by_customer(customer, plan)
            return {"action": "update", "customer": customer, "plan": plan, "keys_updated": n}
        return {"action": "ignored", "reason": "unknown price/customer"}

    if etype == "customer.subscription.deleted":
        customer = obj.get("customer")
        if customer:
            n = keys.set_plan_by_customer(customer, FREE)
            return {"action": "downgrade", "customer": customer, "plan": FREE, "keys_updated": n}
        return {"action": "ignored", "reason": "no customer"}

    return {"action": "ignored", "reason": f"unhandled event {etype}"}
