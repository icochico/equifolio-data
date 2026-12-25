"""Short-TTL response cache for expensive read queries (rank/screen/compare).

Redis-backed when REDIS_URL is set (shared across workers); a transparent no-op
otherwise, so dev/tests never see stale data. Values are JSON.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os

_CLIENT = None
DEFAULT_TTL = 300  # seconds
#: Whether a Redis failure has been logged: once per process, not per request.
_WARNED = False
log = logging.getLogger(__name__)


def _unavailable(exc: Exception) -> None:
    global _WARNED
    if not _WARNED:
        _WARNED = True
        log.warning("response cache unavailable, serving uncached: %s", exc)


def _redis():
    global _CLIENT
    url = os.environ.get("REDIS_URL")
    if not url:
        return None
    if _CLIENT is None:
        import redis

        _CLIENT = redis.from_url(url, decode_responses=True,
                                 socket_timeout=0.5, socket_connect_timeout=0.5)
    return _CLIENT


def make_key(*parts: object) -> str:
    digest = hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()
    return "q:" + digest[:24]


def get(key: str):
    r = _redis()
    if r is None:
        return None
    import redis

    # A cache is an optimisation: Redis down is a miss, not a 500 on every
    # cached endpoint.
    try:
        v = r.get(key)
    except redis.RedisError as exc:
        _unavailable(exc)
        return None
    return json.loads(v) if v else None


def set(key: str, value, ttl: int = DEFAULT_TTL) -> None:
    r = _redis()
    if r is None:
        return
    import redis

    try:
        r.setex(key, ttl, json.dumps(value, default=str))
    except redis.RedisError as exc:
        _unavailable(exc)
