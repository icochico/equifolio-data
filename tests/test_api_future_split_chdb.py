"""/statements (and so /ratios) and /earnings count only splits already in effect,
the rule /fundamentals uses: a split recorded for a later date is not yet in
the price these counts and per-share figures sit beside."""
from __future__ import annotations

import re
from datetime import date, timedelta

import pytest

chdb = pytest.importorskip("chdb")

from src.api import queries  # noqa: E402

_D = lambda n: (date.today() - timedelta(days=n)).isoformat()  # noqa: E731


@pytest.fixture
def s():
    from chdb import session as chs
    s = chs.Session()
    s.query("CREATE TABLE financials_std (symbol String, statement String, period_end Date, "
            "period_type String, field String, value Float64, filed Date, first_filed Date) "
            "ENGINE=ReplacingMergeTree ORDER BY (symbol, period_end, period_type, field, filed)")
    s.query("CREATE TABLE corporate_actions (symbol String, dt Date, kind String, amount Float64, "
            "ingested_at DateTime DEFAULT now()) ENGINE=ReplacingMergeTree(ingested_at) "
            "ORDER BY (symbol, dt, kind)")
    # PAST: 4-for-1 in effect 20 days ago. FUT: 4-for-1 recorded for next week.
    s.query(f"INSERT INTO corporate_actions (symbol, dt, kind, amount) VALUES "
            f"('PAST','{_D(20)}','split',4),('FUT','{_D(-7)}','split',4)")
    rows = []
    for sym in ("PAST", "FUT"):
        for f, v in (("revenue", 1000), ("net_income", 100), ("eps_diluted", 1.0), ("shares_diluted", 100)):
            rows.append(f"('{sym}','income','{_D(90)}','quarterly','{f}',{v},'{_D(60)}','{_D(60)}')")
    s.query("INSERT INTO financials_std VALUES " + ",".join(rows))
    yield s
    s.close()


def _run(s, sql: str, params: dict) -> list[list[str]]:
    def sub(m):
        v = params[m.group(1)]
        return f"'{v}'" if isinstance(v, str) else str(v)
    out = str(s.query(re.sub(r"\{(\w+):[\w()]+\}", sub, sql), "TabSeparated")).strip()
    return [ln.split("\t") for ln in out.splitlines()]


def _statement(s, sym):
    return {r[1]: float(r[2]) for r in _run(s, *queries.statements(sym, "income", "quarterly"))}


def test_statements_apply_a_split_in_effect(s):
    v = _statement(s, "PAST")
    assert v["shares_diluted"] == 400.0 and v["eps_diluted"] == 0.25


def test_statements_ignore_a_split_still_to_come(s):
    v = _statement(s, "FUT")
    assert v["shares_diluted"] == 100.0 and v["eps_diluted"] == 1.0


def test_earnings_ignore_a_split_still_to_come(s):
    sql, params = queries.earnings("FUT")
    rows = _run(s, sql, params)
    assert float(rows[0][1]) == 1.0
    sql, params = queries.earnings("PAST")
    assert float(_run(s, sql, params)[0][1]) == 0.25
