"""Two materialisations never overlap, whichever processes run them."""
from __future__ import annotations

import os
import threading
import time

import pytest

from src.load import compute


def _redis_url() -> str:
    url = os.environ.get("REDIS_URL", "redis://localhost:6379/15")
    redis = pytest.importorskip("redis")
    try:
        redis.from_url(url, socket_connect_timeout=1).ping()
    except Exception:
        pytest.skip("no Redis to share a lock through")
    return url


def test_a_second_run_waits_for_the_first(monkeypatch):
    """The views a run builds are global; a second run beside it re-points them
    mid-query. The second must start only after the first has finished."""
    monkeypatch.setenv("REDIS_URL", _redis_url())
    monkeypatch.setattr(compute, "_LOCK_KEY", "findata:compute:test")
    monkeypatch.setattr(compute, "_LOCK_TTL_S", 10)
    order: list[str] = []

    def second():
        with compute._exclusive("second"):
            order.append("second")

    with compute._exclusive("first"):
        t = threading.Thread(target=second)
        t.start()
        time.sleep(0.5)
        order.append("first done")
    t.join(5)
    assert order == ["first done", "second"]


def test_without_redis_the_lock_is_a_no_op(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    with compute._exclusive("solo"):
        with compute._exclusive("nested"):
            pass
