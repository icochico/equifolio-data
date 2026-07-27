"""Postgres access layer: SQL/params correct, commits happen (fake connection)."""
from __future__ import annotations

from datetime import date

from src.db import pg


class FakeCursor:
    def __init__(self, rows=None):
        self.calls: list[tuple] = []
        self._rows = rows or []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.calls.append(("execute", sql, params))

    def executemany(self, sql, params):
        self.calls.append(("executemany", sql, params))

    def fetchall(self):
        return self._rows


class FakeConn:
    def __init__(self, rows=None):
        self.cur = FakeCursor(rows)
        self.commits = 0

    def cursor(self):
        return self.cur

    def commit(self):
        self.commits += 1


def test_record_job_run_inserts_and_commits():
    conn = FakeConn()
    pg.record_job_run(conn, "ingest:edgar", date(2026, 7, 15), "ok", 2634, None)
    kind, sql, params = conn.cur.calls[0]
    assert kind == "execute" and "INSERT INTO job_runs" in sql
    assert params == ("ingest:edgar", date(2026, 7, 15), "ok", 2634, None)
    assert conn.commits == 1


def test_job_status_maps_latest_run_per_job():
    from datetime import datetime
    conn = FakeConn(rows=[("ingest:edgar", "ok", 2634, datetime(2026, 7, 22, 3, 5), None)])
    out = pg.job_status(conn)
    assert "DISTINCT ON (job)" in conn.cur.calls[0][1]
    assert out[0]["job"] == "ingest:edgar" and out[0]["last_status"] == "ok"
    assert out[0]["last_rows"] == 2634


def test_recent_runs_orders_and_limits():
    from datetime import date as d, datetime
    conn = FakeConn(rows=[("ingest:eod", d(2026, 7, 22), "error", None, "boom",
                           datetime(2026, 7, 22, 22, 30), None)])
    out = pg.recent_runs(conn, limit=10)
    kind, sql, params = conn.cur.calls[0]
    assert "ORDER BY started_at DESC LIMIT" in sql and params == (10,)
    assert out[0]["status"] == "error" and out[0]["message"] == "boom"


def test_upsert_symbols_is_idempotent_upsert():
    conn = FakeConn()
    n = pg.upsert_symbols(conn, [{"ticker": "AAPL", "cik": 320193,
                                  "name": "Apple Inc.", "exchange": "Nasdaq"}])
    kind, sql, params = conn.cur.calls[0]
    assert kind == "executemany" and "ON CONFLICT (ticker) DO UPDATE" in sql
    assert params == [("AAPL", 320193, "Apple Inc.", "Nasdaq")]
    assert n == 1 and conn.commits == 1


def test_upsert_cusip_map_defaults_source_and_confidence():
    conn = FakeConn()
    pg.upsert_cusip_map(conn, [{"cusip": "037833100", "ticker": "AAPL",
                                "issuer": "APPLE INC"}])
    _, sql, params = conn.cur.calls[0]
    assert "ON CONFLICT (cusip) DO UPDATE" in sql
    assert params == [("037833100", "AAPL", "APPLE INC", "name_match", 0.8)]


def test_ingest_state_read_and_upsert():
    conn = FakeConn(rows=[("AAPL", date(2025, 2, 1)), ("MSFT", None)])
    assert pg.ingest_state_map(conn) == {"AAPL": "2025-02-01"}   # None watermark skipped

    conn2 = FakeConn()
    pg.set_ingest_state(conn2, [("AAPL", "2025-02-01")])
    kind, sql, params = conn2.cur.calls[0]
    assert kind == "executemany" and "ON CONFLICT (symbol) DO UPDATE" in sql
    assert params == [("AAPL", "2025-02-01")] and conn2.commits == 1


def test_active_ciks_and_all_symbols_read_rows():
    assert pg.active_ciks(FakeConn(rows=[(320193,), (789019,)])) == [320193, 789019]
    syms = pg.all_symbols(FakeConn(rows=[("AAPL", 320193, "Apple Inc.")]))
    assert syms == [{"ticker": "AAPL", "cik": 320193, "name": "Apple Inc."}]
