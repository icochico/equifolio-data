"""API-key store: store/lookup/revoke/list (dev in-memory path, no DATABASE_URL)."""
from __future__ import annotations

from src.api import keys


def test_store_lookup_revoke_cycle():
    keys.store("h1", "pro", "a@x.com")
    assert keys.lookup_plan("h1") == "pro"

    assert keys.revoke("h1") is True
    assert keys.lookup_plan("h1") is None      # revoked -> no plan
    assert keys.revoke("does-not-exist") is False


def test_list_keys_filters_by_email_and_hides_nothing_secret():
    keys.store("h2", "free", "b@x.com")
    keys.store("h3", "pro", "b@x.com")
    keys.store("h4", "free", "c@x.com")

    b_keys = keys.list_keys("b@x.com")
    assert {k["key_hash"] for k in b_keys} == {"h2", "h3"}
    assert all("email" in k and "plan" in k and "active" in k for k in b_keys)
    # never leaks a plaintext key
    assert all("key" not in k for k in b_keys)
