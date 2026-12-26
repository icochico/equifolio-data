"""The symbols /peers leaves out are worked out once per process and kept."""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from src.api import peer_lists, queries


class _Client:
    def __init__(self, rows=(("B",), ("A'X",)), delay=0.0, exc=None):
        self.rows, self.delay, self.exc, self.calls = rows, delay, exc, 0

    def query(self, sql, parameters=None):
        self.calls += 1
        time.sleep(self.delay)
        if self.exc:
            raise self.exc
        return SimpleNamespace(result_rows=list(self.rows))


@pytest.fixture(autouse=True)
def _reset():
    peer_lists.reset()
    yield
    peer_lists.reset()


def test_requests_at_the_same_time_work_the_lists_out_once():
    client, got = _Client(delay=0.05), []
    threads = [threading.Thread(target=lambda: got.append(peer_lists.get(client)))
               for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert client.calls == len(queries.LEFT_OUT_READS)
    assert len(got) == 12 and all(g is got[0] for g in got)


def test_the_lists_are_read_again_after_fifteen_minutes(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(peer_lists.time, "monotonic", lambda: clock[0])
    client = _Client()
    peer_lists.get(client)
    clock[0] += peer_lists.TTL_SECONDS - 1
    peer_lists.get(client)
    assert client.calls == 3
    clock[0] += 1
    peer_lists.get(client)
    assert client.calls == 6


def test_a_failed_read_is_raised_and_not_kept():
    with pytest.raises(RuntimeError):
        peer_lists.get(_Client(exc=RuntimeError("down")))
    assert peer_lists.get(_Client()).misfits == "'A\\'X', 'B'"
