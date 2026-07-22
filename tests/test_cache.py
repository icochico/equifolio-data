"""Response cache: stable keys, no-op without Redis, roundtrip with a fake client."""
from __future__ import annotations

from src.api import cache


def test_make_key_is_stable_and_param_sensitive():
    assert cache.make_key("rank", "roe", True, 50) == cache.make_key("rank", "roe", True, 50)
    assert cache.make_key("rank", "roe", True, 50) != cache.make_key("rank", "roe", True, 100)
    assert cache.make_key("x").startswith("q:")


def test_no_op_without_redis():
    cache.set("q:whatever", {"a": 1})
    assert cache.get("q:whatever") is None      # no Redis configured -> transparent


class _FakeRedis:
    def __init__(self):
        self.store: dict[str, str] = {}

    def get(self, k):
        return self.store.get(k)

    def setex(self, k, ttl, v):
        self.store[k] = v


def test_roundtrip_with_redis(monkeypatch):
    fake = _FakeRedis()
    monkeypatch.setattr(cache, "_redis", lambda: fake)
    cache.set("q:k", {"hello": "world", "n": 3})
    assert cache.get("q:k") == {"hello": "world", "n": 3}
    assert cache.get("q:missing") is None
