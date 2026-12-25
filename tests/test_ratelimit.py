"""Per-key metering + plan history windowing (in-memory path; no Redis)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from src.api import auth, ratelimit


def test_hit_counts_and_blocks_over_limit():
    kh = "hash-A"
    assert ratelimit.hit(kh, 3) == (True, 1)
    assert ratelimit.hit(kh, 3) == (True, 2)
    assert ratelimit.hit(kh, 3) == (True, 3)
    assert ratelimit.hit(kh, 3) == (False, 4)   # 4th over a limit of 3
    assert ratelimit.usage(kh) == 4


def test_counts_are_per_key():
    ratelimit.hit("hash-B", 10)
    assert ratelimit.usage("hash-B") == 1
    assert ratelimit.usage("hash-never-seen") == 0


def test_history_floor_by_plan():
    assert auth.history_floor(auth.PLANS["pro"]) is None      # full history
    floor = auth.history_floor(auth.PLANS["free"])            # 1 year
    expected = (datetime.now(UTC).date() - timedelta(days=365)).isoformat()
    assert floor == expected


def test_an_unreachable_redis_does_not_fail_requests(monkeypatch):
    import redis

    from src.api import ratelimit

    class Down:
        def incr(self, k): raise redis.ConnectionError("refused")
        def get(self, k): raise redis.TimeoutError("slow")

    monkeypatch.setattr(ratelimit, "_redis", lambda: Down())
    before = ratelimit.usage("down-key")
    ratelimit.hit("down-key", 5)
    assert ratelimit.usage("down-key") == before + 1
