"""Per-key daily request metering. Uses Redis (REDIS_URL) so the limit is shared
across API workers/processes; falls back to a process-local dict for dev/tests.

A counter per (key_hash, UTC day) with a 48h TTL; `hit` increments and reports
whether the request is within the plan's daily allowance.
"""
from __future__ import annotations

import os
from datetime import UTC, datetime

# dev/test fallback: "usage:<hash>:<day>" -> count
_MEM: dict[str, int] = {}
_CLIENT = None


def _day() -> str:
    return datetime.now(UTC).date().isoformat()


def _redis():
    global _CLIENT
    url = os.environ.get("REDIS_URL")
    if not url:
        return None
    if _CLIENT is None:
        import redis  # imported only when Redis is configured

        _CLIENT = redis.from_url(url, decode_responses=True)
    return _CLIENT


def hit(key_hash: str, limit: int) -> tuple[bool, int]:
    """Increment today's counter for the key; return (allowed, count_after_increment).
    allowed is False once the count exceeds the plan's daily limit."""
    bucket = f"usage:{key_hash}:{_day()}"
    r = _redis()
    if r is not None:
        count = int(r.incr(bucket))
        if count == 1:
            r.expire(bucket, 172_800)  # 48h — comfortably covers the UTC day
    else:
        count = _MEM.get(bucket, 0) + 1
        _MEM[bucket] = count
    return count <= limit, count


def usage(key_hash: str) -> int:
    """Requests counted for the key so far today."""
    bucket = f"usage:{key_hash}:{_day()}"
    r = _redis()
    if r is not None:
        v = r.get(bucket)
        return int(v) if v else 0
    return _MEM.get(bucket, 0)
