"""An EPS no company earns is a mistagged share count, and is served as absent."""
from __future__ import annotations

import re

import pytest

chdb = pytest.importorskip("chdb")

from src.api import queries  # noqa: E402


@pytest.fixture
def s():
    from chdb import session as chs
    s = chs.Session()
    s.query("CREATE TABLE financials_std (symbol String, statement String, period_end Date, period_type String, "
            "field String, value Float64, filed Date, first_filed Date) "
            "ENGINE=ReplacingMergeTree ORDER BY (symbol, period_end, period_type, field, filed)")
    s.query("CREATE TABLE corporate_actions (symbol String, dt Date, kind String, amount Float64, "
            "ingested_at DateTime DEFAULT now()) ENGINE=ReplacingMergeTree(ingested_at) "
            "ORDER BY (symbol, dt, kind)")
    rows = [("ICE", "2015-03-31", "eps_diluted", 112_000_000), ("ICE", "2015-03-31", "eps_basic", 3.2),
            ("ICE", "2015-03-31", "net_income", 357e6), ("ICE", "2015-03-31", "revenue", 850e6),
            ("BRK.A", "2024-03-31", "eps_diluted", 70_000), ("BRK.A", "2024-03-31", "net_income", 1e11)]
    s.query("INSERT INTO financials_std VALUES " + ",".join(
        f"('{a}','income','{b}','quarterly','{c}',{d},'2025-01-01','2025-01-01')" for a, b, c, d in rows))
    yield s
    s.close()


def _run(s, q):
    sql, params = q
    sql = re.sub(r"\{(\w+):(\w+)[()\w]*\}", lambda m: str(params[m[1]]) if m[2].startswith("UInt")
                 else str(params[m[1]]) if isinstance(params[m[1]], list) else f"'{params[m[1]]}'", sql)
    return [ln.split("\t") for ln in str(s.query(sql, "TabSeparated")).strip().splitlines()]


def test_earnings_leave_it_out_and_keep_the_quarter(s):
    (row,) = _run(s, queries.earnings("ICE"))
    assert row[1] == "\\N" and float(row[2]) == 3.2 and float(row[3]) == 357e6


def test_statements_leave_it_out(s):
    fields = {r[1] for r in _run(s, queries.statements("ICE", "income", "quarterly"))}
    assert fields == {"eps_basic", "net_income", "revenue"}


def test_the_highest_real_eps_is_kept(s):
    assert float(_run(s, queries.earnings("BRK.A"))[0][1]) == 70_000
