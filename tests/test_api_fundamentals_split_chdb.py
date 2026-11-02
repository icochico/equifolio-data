"""/v1/fundamentals share counts on today's share basis, as /v1/statements serves them.

The API multiplies these counts by the live price. Between a split and the next
filing the filed count is pre-split while the price is not: CrowdStrike's
4-for-1 of 2026-07-02 would have shown a quarter of its market value, four
times its EPS, and a quarter of its P/E, P/S and P/B until the September 10-Q.
"""
from __future__ import annotations

import re
from datetime import date, timedelta

import pytest

chdb = pytest.importorskip("chdb")

from src.api import queries, ttm  # noqa: E402

_D = lambda n: (date.today() - timedelta(days=n)).isoformat()  # noqa: E731


def _session():
    from chdb import session as chs
    s = chs.Session()
    s.query("CREATE TABLE financials_std (symbol String, period_end Date, period_type String, "
            "field String, value Float64, filed Date, first_filed Date) "
            "ENGINE=ReplacingMergeTree ORDER BY (symbol, period_end, period_type, field, filed)")
    s.query("CREATE TABLE corporate_actions (symbol String, dt Date, kind String, amount Float64, "
            "ingested_at DateTime DEFAULT now()) ENGINE=ReplacingMergeTree(ingested_at) "
            "ORDER BY (symbol, dt, kind)")
    # SPL: last quarter filed 60 days ago on 100 shares, 4-for-1 split 20 days ago.
    # RST: a quarter filed before its split and restated on the new basis after it.
    # FUT: a split recorded for next week is not in today's price yet.
    s.query(f"INSERT INTO corporate_actions (symbol, dt, kind, amount) VALUES "
            f"('SPL','{_D(20)}','split',4),('RST','{_D(200)}','split',4),('FUT','{_D(-7)}','split',4)")
    rows = []
    for sym in ("SPL", "FUT"):
        for f, v in (("revenue", 1000), ("net_income", 100), ("shares_diluted", 100),
                     ("shares_outstanding", 100)):
            rows.append(f"('{sym}','{_D(90)}','quarterly','{f}',{v},'{_D(60)}','{_D(60)}')")
    for f, v, filed in (("shares_diluted", 100, _D(250)), ("shares_diluted", 400, _D(150))):
        rows.append(f"('RST','{_D(280)}','quarterly','{f}',{v},'{filed}','{_D(250)}')")
    rows.append(f"('SPL','{_D(90)}','quarterly','stockholders_equity',500,'{_D(60)}','{_D(60)}')")
    s.query("INSERT INTO financials_std VALUES " + ",".join(rows))
    return s


def _run(s, sql: str, params: dict) -> list[list[str]]:
    def sub(m):
        v = params[m.group(1)]
        return "[" + ",".join(f"'{x}'" for x in v) + "]" if isinstance(v, list) else f"'{v}'"
    out = str(s.query(re.sub(r"\{(\w+):[\w()]+\}", sub, sql), "TabSeparated")).strip()
    return [ln.split("\t") for ln in out.splitlines()]


def _values(syms):
    s = _session()
    try:
        sql, params = queries.fundamentals(syms, list(ttm.FIELDS))
        return {(r[0], r[1]): float(r[4]) for r in _run(s, sql, params)}
    finally:
        s.close()


def test_a_split_after_the_filing_scales_the_share_counts():
    v = _values(["SPL"])
    assert v[("SPL", "shares_diluted")] == 400.0
    assert v[("SPL", "shares_outstanding")] == 400.0


def test_flows_and_balances_are_not_scaled():
    v = _values(["SPL"])
    assert v[("SPL", "revenue")] == 1000.0
    assert v[("SPL", "net_income")] == 100.0
    assert v[("SPL", "stockholders_equity")] == 500.0


def test_a_count_restated_after_the_split_is_not_scaled_again():
    assert _values(["RST"])[("RST", "shares_diluted")] == 400.0


def test_a_split_still_to_come_is_not_applied():
    assert _values(["FUT"])[("FUT", "shares_diluted")] == 100.0


def test_row_shape_is_what_ttm_trailing_reads():
    s = _session()
    try:
        sql, params = queries.fundamentals(["SPL"], list(ttm.FIELDS))
        rows = _run(s, sql, params)
    finally:
        s.close()
    # symbol, field, period_type, period_end, value, first_filed
    assert all(len(r) == 6 for r in rows) and {r[2] for r in rows} == {"quarterly"}
