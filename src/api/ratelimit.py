"""Per-key daily request metering. Uses Redis (REDIS_URL) so the limit is shared
across API workers/processes; falls back to a process-local dict for dev/tests.

A counter per (key_hash, UTC day) with a 48h TTL; `hit` increments and reports
whether the request is within the plan's daily allowance.
"""
from __future__ import annotations

import logging
import os
from datetime import UTC, datetime

# dev/test fallback: "usage:<hash>:<day>" -> count
_MEM: dict[str, int] = {}
_CLIENT = None
log = logging.getLogger(__name__)


def _day() -> str:
    return datetime.now(UTC).date().isoformat()


def _redis():
    global _CLIENT
    url = os.environ.get("REDIS_URL")
    if not url:
        return None
    if _CLIENT is None:
        import redis  # imported only when Redis is configured

        _CLIENT = redis.from_url(url, decode_responses=True,
                                 socket_timeout=0.5, socket_connect_timeout=0.5)
    return _CLIENT


def _shared_hit(bucket: str) -> int | None:
    """The shared counter after this request, or None without Redis. Metering
    must not take the API down: with Redis unreachable every request failed."""
    r = _redis()
    if r is None:
        return None
    import redis

    try:
        count = int(r.incr(bucket))
        if count == 1:
            r.expire(bucket, 172_800)  # 48h — comfortably covers the UTC day
        return count
    except redis.RedisError as exc:
        log.warning("request metering unavailable, counting in process: %s", exc)
        return None


def hit(key_hash: str, limit: int) -> tuple[bool, int]:
    """Increment today's counter for the key; return (allowed, count_after_increment).
    allowed is False once the count exceeds the plan's daily limit."""
    bucket = f"usage:{key_hash}:{_day()}"
    count = _shared_hit(bucket)
    if count is None:
        count = _MEM.get(bucket, 0) + 1
        _MEM[bucket] = count
    return count <= limit, count


def usage(key_hash: str) -> int:
    """Requests counted for the key so far today."""
    bucket = f"usage:{key_hash}:{_day()}"
    r = _redis()
    if r is not None:
        import redis

        try:
            v = r.get(bucket)
            return int(v) if v else 0
        except redis.RedisError as exc:
            log.warning("request metering unavailable, counting in process: %s", exc)
    return _MEM.get(bucket, 0)
