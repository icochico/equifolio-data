"""What a company has filed since its review: read from what is stored."""
from __future__ import annotations

import re

import pytest

chdb = pytest.importorskip("chdb")

from src.api import queries  # noqa: E402


@pytest.fixture
def s():
    from chdb import session as chs
    s = chs.Session()
    s.query("CREATE TABLE financials_std (symbol String, period_type String, filed Date, tag String) "
            "ENGINE=MergeTree ORDER BY symbol")
    s.query("CREATE TABLE eightk_events (symbol String, filed Date, url String) ENGINE=MergeTree ORDER BY symbol")
    s.query("INSERT INTO financials_std VALUES ('A','quarterly','2026-11-01','Revenues'),"
            "('A','annual','2026-12-05','Revenues'),('A','quarterly','2026-12-05','Revenues'),"
            # From an earnings release: the 8-K is the filing.
            "('A','quarterly','2026-12-20','8-K:revenue')")
    s.query("INSERT INTO eightk_events VALUES ('A','2026-12-05','u1'),('A','2026-12-09','u2')")
    yield s
    s.close()


def ask(s, symbol, after):
    sql, p = queries.newest_filing(symbol, after)
    sql = re.sub(r"\{(\w+):\w+\}", lambda m: f"'{p[m[1]]}'", sql)
    return [ln.split("\t") for ln in str(s.query(sql, "TabSeparated")).splitlines()]


def test_the_newest_since_a_day_and_nothing_when_there_is_none(s):
    assert ask(s, "a", "2026-11-15") == [["8-K", "2026-12-09", "u2"]]
    assert ask(s, "A", "2026-12-09") == []
    assert ask(s, "B", "2026-01-01") == []


def test_a_report_outranks_the_8k_of_its_day(s):
    s.query("ALTER TABLE eightk_events DELETE WHERE url = 'u2' SETTINGS mutations_sync=1")
    assert ask(s, "A", "2026-12-04")[0][:2] == ["annual report", "2026-12-05"]
