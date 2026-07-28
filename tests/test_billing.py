"""Stripe billing: signature verification, event lifecycle, webhook route."""
from __future__ import annotations

import hashlib
import hmac
import json
import time

import pytest

from src.api import billing, keys


def _sign(payload: bytes, secret: str, ts: int | None = None) -> str:
    ts = ts or int(time.time())
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


def test_verify_signature_accepts_valid_rejects_tampered_and_stale():
    secret, body = "whsec_test", b'{"a":1}'
    hdr = _sign(body, secret)
    assert billing.verify_signature(body, hdr, secret) is True
    assert billing.verify_signature(b'{"a":2}', hdr, secret) is False      # tampered body
    assert billing.verify_signature(body, hdr, "whsec_other") is False     # wrong secret
    old = _sign(body, secret, ts=int(time.time()) - 10_000)
    assert billing.verify_signature(body, old, secret) is False            # stale
    assert billing.verify_signature(body, None, secret) is False


def test_checkout_completed_upgrades_email_and_links_customer():
    keys.store("h1", "free", "buyer@x.com")
    ev = {"type": "checkout.session.completed", "data": {"object": {
        "customer_email": "buyer@x.com", "customer": "cus_1",
        "metadata": {"plan": "pro"}}}}
    r = billing.apply_event(ev, prices={})
    assert r["action"] == "upgrade" and r["keys_updated"] == 1
    assert keys.lookup_plan("h1") == "pro"


def test_subscription_deleted_downgrades_customer_to_free():
    keys.store("h2", "pro", "sub@x.com")
    keys.set_plan_by_email("sub@x.com", "pro", customer_id="cus_2")
    ev = {"type": "customer.subscription.deleted", "data": {"object": {"customer": "cus_2"}}}
    r = billing.apply_event(ev, prices={})
    assert r["action"] == "downgrade" and keys.lookup_plan("h2") == "free"


def test_subscription_updated_sets_plan_from_price():
    keys.store("h3", "free", "up@x.com")
    keys.set_plan_by_email("up@x.com", "free", customer_id="cus_3")
    ev = {"type": "customer.subscription.updated", "data": {"object": {
        "customer": "cus_3", "items": {"data": [{"price": {"id": "price_pro"}}]}}}}
    r = billing.apply_event(ev, prices={"price_pro": "pro"})
    assert r["action"] == "update" and keys.lookup_plan("h3") == "pro"


def test_unhandled_and_bad_plan_are_ignored():
    assert billing.apply_event({"type": "invoice.paid", "data": {"object": {}}})["action"] == "ignored"
    keys.store("h4", "free", "b@x.com")
    ev = {"type": "checkout.session.completed", "data": {"object": {
        "customer_email": "b@x.com", "metadata": {"plan": "enterprise"}}}}  # unknown plan
    assert billing.apply_event(ev, prices={})["action"] == "ignored"
    assert keys.lookup_plan("h4") == "free"


def test_webhook_route(monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from src.api.main import app
    client = TestClient(app)

    # disabled without the secret
    assert client.post("/v1/billing/webhook", content=b"{}").status_code == 503

    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_test")
    keys.store("h5", "free", "route@x.com")
    body = json.dumps({"type": "checkout.session.completed", "data": {"object": {
        "customer_email": "route@x.com", "customer": "cus_5",
        "metadata": {"plan": "pro"}}}}).encode()

    # bad signature -> 400
    assert client.post("/v1/billing/webhook", content=body,
                       headers={"Stripe-Signature": "t=1,v1=bad"}).status_code == 400
    # valid signature -> applied
    r = client.post("/v1/billing/webhook", content=body,
                    headers={"Stripe-Signature": _sign(body, "whsec_test")})
    assert r.status_code == 200 and r.json()["action"] == "upgrade"
    assert keys.lookup_plan("h5") == "pro"
