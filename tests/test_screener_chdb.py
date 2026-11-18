"""Rank/screen SQL executed against ClickHouse (chdb) over a metric_values fixture.
Guards the argMax-latest and pivot behavior that mock tests can't catch."""
from __future__ import annotations

import re

import pytest

chdb = pytest.importorskip("chdb")

from src.api import queries  # noqa: E402


def _session():
    from chdb import session as chs

    s = chs.Session()
    s.query("CREATE TABLE metric_values (symbol String, metric String, dt Date, "
            "period_type String, value Float64) ENGINE=MergeTree ORDER BY (metric,symbol,dt)")
    # What the screen's common-stock filter reads (security_lines): CCCP is
    # CCC's preferred, and shares its filings.
    for ddl in ("company_profiles (symbol String, cik UInt32)",
                "class_shares (symbol String, cik UInt64)",
                "snap_13f_holder_counts (symbol String, period_end Date, n UInt64)",
                "eod_bars (symbol String, dt Date, close Float64)",
                # The latest-value grid's earnings-release dates (none here).
                "financials_std (symbol String, period_end Date, period_type String, "
                "field String, value Float64, filed Date, tag String)"):
        s.query(f"CREATE TABLE {ddl} ENGINE=MergeTree ORDER BY symbol")
    s.query("INSERT INTO company_profiles VALUES ('CCC', 3), ('CCCP', 3)")
    s.query("INSERT INTO snap_13f_holder_counts VALUES ('CCC', '2025-12-31', 50), "
            "('CCCP', '2025-12-31', 2)")
    s.query(
        "INSERT INTO metric_values VALUES "
        "('CCCP','roe','2025-12-31','q',40),('CCCP','pe_ratio','2025-12-31','d',8),"
        "('AAA','roe','2025-09-30','q',10),('AAA','roe','2025-12-31','q',25),"
        "('AAA','pe_ratio','2025-12-31','d',12),"
        "('BBB','roe','2025-12-31','q',18),('BBB','pe_ratio','2025-12-31','d',25),"
        "('CCC','roe','2025-12-31','q',40),('CCC','pe_ratio','2025-12-31','d',8)")
    return s


def _run(sess, sql: str, params: dict) -> list[str]:
    # chdb has no clickhouse-connect params; inline the bound values for the test.
    def sub(m):
        v = params[m.group(1)]
        return f"'{v}'" if isinstance(v, str) else str(v)
    q = re.sub(r"\{(\w+):\w+\}", sub, sql)
    return str(sess.query(q + " FORMAT CSV")).strip().splitlines()


def test_rank_uses_latest_value_and_orders():
    sql, p = queries.rank("roe", limit=3, desc=True)
    # AAA's latest roe is 25 (not the older 10); order CCC(40) > AAA(25) > BBB(18)
    assert _run(_session(), sql, p) == ['"CCC",40', '"AAA",25', '"BBB",18']


def test_screen_ands_filters_and_returns_metric_values():
    sql, p, cols = queries.screen([("roe", "gte", 20.0), ("pe_ratio", "lte", 15.0)],
                                  order_by="roe")
    assert cols == ["roe", "pe_ratio"]
    # BBB excluded (roe 18 < 20, pe 25 > 15); CCC then AAA by roe desc
    assert _run(_session(), sql, p) == ['"CCC",40,8', '"AAA",25,12']


def test_a_preferred_line_is_neither_screened_nor_ranked():
    # CCCP (CCC's preferred) carries CCC's ROE and passes every filter CCC does.
    s = _session()
    sql, p, _ = queries.screen([("roe", "gte", 20.0)], order_by="roe")
    assert not any(r.startswith('"CCCP"') for r in _run(s, sql, p))
    sql, p = queries.rank("roe", limit=10)
    assert not any(r.startswith('"CCCP"') for r in _run(s, sql, p))


def test_a_missing_metric_fails_a_filter_zero_would_pass():
    # DDD has a P/E and no ROE: argMaxIf read its ROE as 0, and 0 <= 30
    # passed it (banks passed "net debt / EBITDA <= 3" the same way).
    s = _session()
    s.query("INSERT INTO metric_values VALUES ('DDD','pe_ratio','2025-12-31','d',9)")
    sql, p, _ = queries.screen([("roe", "lte", 30.0), ("pe_ratio", "lte", 15.0)], order_by="pe_ratio")
    rows = _run(s, sql, p)
    assert not any(r.startswith('"DDD"') for r in rows), rows
    assert any(r.startswith('"AAA"') for r in rows), rows
