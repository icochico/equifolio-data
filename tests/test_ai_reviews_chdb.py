"""ai_reviews reads against a real ClickHouse engine (chdb): one row per review, newest wins."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

chdb = pytest.importorskip("chdb")

from src.api import queries  # noqa: E402

DDL = Path(__file__).parent.parent / "src/db/clickhouse/ddl/051_ai_reviews.sql"


@pytest.fixture
def s():
    from chdb import session
    s = session.Session()
    s.query("DROP DATABASE IF EXISTS aireviews")
    s.query("CREATE DATABASE aireviews ENGINE = Atomic")
    s.query("USE aireviews")
    lines = DDL.read_text().splitlines()
    s.query("\n".join(x for x in lines if not x.startswith("--")).strip().rstrip(";"))
    return s


def _put(s, rid, *, symbol="MSFT", model="m", status="done", started="2026-10-20 10:00:00",
         updated="2026-10-20 10:00:00", result="{}", timings="{}"):
    s.query("INSERT INTO ai_reviews (review_id, symbol, model, status, started_at, "
            "used_restricted_inputs, result, step_timings, updated_at) VALUES "
            f"('{rid}','{symbol}','{model}','{status}','{started}',0,'{result}','{timings}',"
            f"'{updated}')")


def _run(s, sql, params):
    for k, v in params.items():
        if isinstance(v, str):
            sql = sql.replace("{" + k + ":String}", f"'{v}'")
        else:
            sql = sql.replace("{" + k + ":UInt32}", str(v))
    return [json.loads(x) for x in str(s.query(sql, "JSONEachRow")).splitlines() if x.strip()]


def test_put_review_roundtrip(s):
    _put(s, "r1", status="running", updated="2026-10-20 10:00:00")
    _put(s, "r1", status="done", updated="2026-10-20 10:05:00", result='{"score":71}')
    rows = _run(s, *queries.ai_reviews("MSFT", 5, None))
    assert len(rows) == 1 and rows[0]["status"] == "done"
    assert json.loads(rows[0]["result"]) == {"score": 71}


def test_get_latest_done_only(s):
    _put(s, "old", started="2026-10-20 10:00:00")
    _put(s, "new", status="failed", started="2026-10-22 10:00:00")
    assert [r["review_id"] for r in _run(s, *queries.ai_reviews("MSFT", 1, None))] == ["new"]
    assert [r["review_id"] for r in _run(s, *queries.ai_reviews("MSFT", 1, "done"))] == ["old"]


def test_timings_last_n_for_model(s):
    for i, d in enumerate(("18", "19", "20", "21")):
        _put(s, f"r{i}", started=f"2026-10-{d} 10:00:00", timings=f'{{"n":{i}}}')
    _put(s, "other", model="x", started="2026-10-23 10:00:00", timings='{"n":99}')
    _put(s, "bad", status="failed", started="2026-10-24 10:00:00", timings='{"n":98}')
    rows = _run(s, *queries.ai_review_timings("m", 2))
    assert [json.loads(r["step_timings"])["n"] for r in rows] == [3, 2]
