"""fair_values reads against a real ClickHouse engine (chdb): latest wins, tombstones hide."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

chdb = pytest.importorskip("chdb")

from src.api import queries  # noqa: E402

DDL = Path(__file__).parent.parent / "src/db/clickhouse/ddl/050_fair_values.sql"
NOW = datetime.now(UTC).replace(microsecond=0)


def _ts(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S")


@pytest.fixture
def s():
    from chdb import session
    s = session.Session()
    s.query("DROP DATABASE IF EXISTS fairvalues")
    s.query("CREATE DATABASE fairvalues ENGINE = Atomic")
    s.query("USE fairvalues")
    lines = DDL.read_text().splitlines()
    ddl = "\n".join(x for x in lines if not x.startswith("--"))
    s.query(ddl.strip().rstrip(";"))
    return s


def _put(s, symbol, days_ago, *, payload="p", source="model", upside=1.0, reliable=1, version=3,
         vq=50, deleted=0):
    vq_sql = "NULL" if vq is None else str(vq)
    s.query("INSERT INTO fair_values (symbol, source, payload, upside_pct, reliable, "
            "model_version, "
            f"vq_score, deleted, computed_at) VALUES ('{symbol}','{source}','{payload}',{upside},"
            f"{reliable},{version},{vq_sql},{deleted},'{_ts(days_ago)}')")


def _run(s, sql, params):
    for k, v in params.items():
        if isinstance(v, list):
            lit = "[" + ",".join(f"'{x}'" for x in v) + "]"
            sql = sql.replace("{" + k + ":Array(String)}", lit)
        elif isinstance(v, str):
            sql = sql.replace("{" + k + ":String}", f"'{v}'")
        else:
            for t in ("UInt16", "UInt32"):
                sql = sql.replace("{" + k + ":" + t + "}", str(v))
    return [json.loads(x) for x in str(s.query(sql, "JSONEachRow")).splitlines() if x.strip()]


def test_latest_row_wins(s):
    _put(s, "MSFT", 2, payload="old")
    _put(s, "MSFT", 1, payload="new")
    rows = _run(s, *queries.fair_values(["MSFT"], "model"))
    assert [r["payload"] for r in rows] == ["new"]


def test_tombstone_hides_symbol(s):
    _put(s, "MSFT", 2, payload="old")
    _put(s, "AAPL", 2, payload="keep")
    _put(s, "MSFT", 1, payload="", deleted=1)
    rows = _run(s, *queries.fair_values(["MSFT", "AAPL"], "model"))
    assert [r["symbol"] for r in rows] == ["AAPL"]
    # a later write after the tombstone brings the symbol back
    _put(s, "MSFT", 0.5, payload="back")
    assert {r["symbol"] for r in _run(s, *queries.fair_values(["MSFT"], "model"))} == {"MSFT"}


def test_source_is_separate(s):
    _put(s, "MSFT", 1, source="model", payload="m")
    _put(s, "MSFT", 1, source="review", payload="r")
    assert [r["payload"] for r in _run(s, *queries.fair_values(["MSFT"], "review"))] == ["r"]


def test_value_quality_filters_and_orders(s):
    _put(s, "LOW", 1, vq=60, upside=5)
    _put(s, "TIEB", 1, vq=90, upside=2)
    _put(s, "TIEA", 1, vq=90, upside=9)
    _put(s, "NOVQ", 1, vq=None)
    _put(s, "UNREL", 1, vq=99, reliable=0)
    _put(s, "OLDMV", 1, vq=99, version=2)
    _put(s, "STALE", 10, vq=99)
    _put(s, "REVIEWED", 1, vq=99, source="review")
    _put(s, "GONE", 3, vq=99)
    _put(s, "GONE", 1, vq=99, deleted=1)
    rows = _run(s, *queries.value_quality(10, 7, 3))
    assert [r["symbol"] for r in rows] == ["TIEA", "TIEB", "LOW"]
    assert len(rows) == 3
    assert len(_run(s, *queries.value_quality(2, 7, 3))) == 2
