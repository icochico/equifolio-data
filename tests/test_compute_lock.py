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


def test_a_long_run_keeps_its_lease_and_a_dead_one_loses_it(monkeypatch):
    """A fixed four-hour lock outlived a replaced container's run and blocked
    the real-time poller for hours. The lock is now a short lease, renewed
    while the run lives."""
    url = _redis_url()
    import redis

    monkeypatch.setenv("REDIS_URL", url)
    monkeypatch.setattr(compute, "_LOCK_KEY", "findata:compute:lease-test")
    monkeypatch.setattr(compute, "_LOCK_TTL_S", 2)
    monkeypatch.setattr(compute, "_LOCK_RENEW_S", 0.5)
    r = redis.from_url(url)
    with compute._exclusive("long"):
        time.sleep(3)  # longer than one lease
        assert r.exists("findata:compute:lease-test"), "the live run lost its lease"
    assert not r.exists("findata:compute:lease-test")
    # A holder that dies without releasing: its lease lapses on its own.
    r.lock("findata:compute:lease-test", timeout=1).acquire(blocking=False)
    time.sleep(1.5)
    assert not r.exists("findata:compute:lease-test")
