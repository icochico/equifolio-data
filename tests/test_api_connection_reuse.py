"""The API reuses its database connections (DATA-P-02).

Every /v1 request used to open a Postgres connection for the API-key lookup
and a ClickHouse client whose init sequence runs its own setup queries.
"""
from __future__ import annotations

import sys
import threading
import types

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from src.api import deps, keys


class _Cur:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.conn.queries += 1
        self.params = params
        if sql.startswith("UPDATE"):
            self.rowcount = int(params[0] in self.conn.active)
            self.conn.active.discard(params[0])

    def fetchone(self):
        return ("pro",) if self.params and self.params[0] in self.conn.active else None


class _Conn:
    def __init__(self, active):
        self.active = active
        self.queries = 0
        self.closed = False
        self.autocommit = False

    def cursor(self):
        return _Cur(self)

    def commit(self):
        pass

    def close(self):
        self.closed = True


@pytest.fixture
def fake_pg(monkeypatch):
    from src.db import pg

    made: list[_Conn] = []
    active = {"k1", "k2", "k3"}

    def connect(dsn=None):
        c = _Conn(active)
        made.append(c)
        return c

    monkeypatch.setenv("DATABASE_URL", "postgresql://unused")
    monkeypatch.setattr(pg, "connect", connect)
    keys._reset_for_tests()
    yield made, active
    keys._reset_for_tests()


def test_key_lookups_share_one_postgres_connection(fake_pg):
    made, _ = fake_pg
    for _ in range(5):
        for h in ("k1", "k2", "k3", "nope"):
            keys.lookup_plan(h)
    assert len(made) == 1
    assert not made[0].closed


def test_a_valid_key_is_looked_up_once_per_ttl(fake_pg, monkeypatch):
    made, active = fake_pg
    now = [1000.0]
    monkeypatch.setattr(keys, "_now", lambda: now[0])
    for _ in range(10):
        assert keys.lookup_plan("k1") == "pro"
    assert made[0].queries == 1

    # revoked elsewhere (CLI, another process): visible once the entry expires
    active.discard("k1")
    now[0] += keys.PLAN_CACHE_TTL - 1
    assert keys.lookup_plan("k1") == "pro"
    now[0] += 2
    assert keys.lookup_plan("k1") is None


def test_unknown_keys_are_not_cached(fake_pg):
    """A key minted a moment ago must work at once."""
    made, active = fake_pg
    assert keys.lookup_plan("new") is None
    active.add("new")
    assert keys.lookup_plan("new") == "pro"


def test_revoking_in_this_process_drops_the_cached_plan(fake_pg):
    assert keys.lookup_plan("k2") == "pro"
    assert keys.revoke("k2") is True
    assert keys.lookup_plan("k2") is None


def test_a_connection_the_server_dropped_is_replaced_without_failing_the_request(fake_pg):
    """Postgres (or a proxy) closes idle connections; the pooled one that went
    stale is dropped and the lookup retried on a fresh one."""
    made, _ = fake_pg
    import psycopg

    keys.lookup_plan("k1")
    stale = made[0]
    orig = _Cur.execute

    def execute(self, sql, params=None):
        if self.conn is stale:
            raise psycopg.OperationalError("server closed the connection unexpectedly")
        return orig(self, sql, params)

    _Cur.execute = execute
    try:
        assert keys.lookup_plan("k2") == "pro"
    finally:
        _Cur.execute = orig
    assert stale.closed and len(made) == 2


def test_a_lookup_that_fails_on_a_fresh_connection_too_raises(fake_pg):
    made, _ = fake_pg
    import psycopg

    def failing(self, sql, params=None):
        raise psycopg.OperationalError("connection refused")

    orig = _Cur.execute
    _Cur.execute = failing
    try:
        with pytest.raises(psycopg.OperationalError):
            keys.lookup_plan("k2")
    finally:
        _Cur.execute = orig
    assert made and all(c.closed for c in made)
    assert keys.lookup_plan("k3") == "pro"


@pytest.fixture
def fake_ch(monkeypatch):
    made = []

    def get_client(**kw):
        c = types.SimpleNamespace(kw=kw)
        made.append(c)
        return c

    monkeypatch.setitem(sys.modules, "clickhouse_connect",
                        types.SimpleNamespace(get_client=get_client))
    deps._reset_for_tests()
    yield made
    deps._reset_for_tests()


def test_requests_reuse_one_clickhouse_client(fake_ch):
    app = FastAPI()
    seen = []

    @app.get("/q")
    def q(client=Depends(deps.get_client)):
        seen.append(id(client))
        return {}

    with TestClient(app) as tc:
        for _ in range(10):
            assert tc.get("/q").status_code == 200
    assert len(fake_ch) == 1
    assert len(set(seen)) == 1


def test_concurrent_requests_never_share_a_client(fake_ch):
    """clickhouse-connect clients are not safe for concurrent queries."""
    gate = threading.Barrier(3)
    got = []

    def borrow():
        gen = deps.get_client()
        c = next(gen)
        got.append(c)
        gate.wait()
        gen.close()

    ts = [threading.Thread(target=borrow) for _ in range(3)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len({id(c) for c in got}) == 3
    # all three are kept for the next requests
    again = [next(deps.get_client()) for _ in range(3)]
    assert {id(c) for c in again} <= {id(c) for c in got}
    assert len(fake_ch) == 3


def test_a_pooled_client_holds_no_server_session(fake_ch):
    """clickhouse-connect gives each client a session id. A query that outlived
    the client's timeout keeps running on the server and holds that session,
    so the next request lent the same client would fail SESSION_IS_LOCKED.
    The API keeps no session state, so its clients take none."""
    gen = deps.get_client()
    client = next(gen)
    gen.close()
    assert client.kw["autogenerate_session_id"] is False
