"""Universe-wide intermediates are read from snapshots, not rebuilt per request.

`/holder-changes` (DATA-P-03) scanned two whole 13F quarters across every
symbol to find the filers that reported both. The intermediates now live in
refreshable materialized views (DDL 052+), recomputed by ClickHouse every 15
minutes. The answers must not change: each query is run here beside the SQL
it replaced, frozen below, on the same fixture.
"""
import json
import os
import re
from datetime import date, timedelta

import pytest

chdb = pytest.importorskip("chdb")

from src.api import queries  # noqa: E402
from src.load import migrate  # noqa: E402


# ── The SQL as it was before, verbatim ───────────────────────────────────────
def _old_holder_changes(symbol, direction="up", limit=3):
    order = "DESC" if direction == "up" else "ASC"
    sql = (
        "WITH q AS ("
        "    SELECT period_end, count(DISTINCT holder_cik) AS filers "
        "    FROM institutional_holdings WHERE symbol = {symbol:String} "
        "    GROUP BY period_end ORDER BY period_end DESC LIMIT 8"
        "), reported AS ("
        "    SELECT max(period_end) FROM q "
        "    WHERE filers >= (SELECT max(filers) FROM q) / 2"
        "), prior AS ("
        "    SELECT max(period_end) FROM q WHERE period_end < (SELECT * FROM reported)"
        "), filed_both AS ("
        "    SELECT holder_cik FROM institutional_holdings "
        "    WHERE period_end IN ((SELECT * FROM reported), (SELECT * FROM prior)) "
        "    GROUP BY holder_cik HAVING uniqExact(period_end) = 2"
        "), pos AS ("
        "    SELECT holder_cik, period_end, argMax(holder_name, filed) AS nm, "
        "           argMax(shares, filed) AS sh "
        "    FROM institutional_holdings "
        "    WHERE symbol = {symbol:String} "
        "    AND period_end IN ((SELECT * FROM reported), (SELECT * FROM prior)) "
        "    AND holder_cik IN (SELECT holder_cik FROM filed_both) "
        "    GROUP BY holder_cik, period_end"
        ") "
        "SELECT argMax(nm, period_end) AS name, holder_cik, "
        "       sumIf(sh, period_end = (SELECT * FROM reported)) AS shares_now, "
        "       sumIf(sh, period_end = (SELECT * FROM prior)) AS shares_prior, "
        "       countIf(period_end = (SELECT * FROM reported)) > 0 AS held_now, "
        "       countIf(period_end = (SELECT * FROM prior)) > 0 AS held_prior, "
        "       (SELECT * FROM reported) AS period, (SELECT * FROM prior) AS prior_period "
        "FROM pos GROUP BY holder_cik "
        "HAVING shares_now != shares_prior "
        f"ORDER BY shares_now - shares_prior {order} LIMIT {{lim:UInt32}}"
    )
    return sql, {"symbol": symbol.upper(), "lim": limit}


# ── Fixture ──────────────────────────────────────────────────────────────────
DDL = os.path.join(os.path.dirname(migrate.__file__), "..", "db", "clickhouse", "ddl")


def _quarter_ends(n):
    """The last `n` quarter ends before today, oldest first."""
    out, d = [], date.today().replace(day=1)
    while len(out) < n:
        d -= timedelta(days=1)
        if d.month in (3, 6, 9, 12):
            out.append(d)
        d = d.replace(day=1)
    return out[::-1]


Q1, Q2, Q3, Q4 = _quarter_ends(4)   # Q4 is the newest: a thin slice of early filers
FILLER_SYMBOLS, FILLER_HOLDERS = 200, 40


def _apply(s, *files):
    """The production DDL, with small granules so key pruning shows at fixture scale."""
    for f in files:
        for stmt in migrate.statements(os.path.join(DDL, f)):
            if stmt.startswith("CREATE TABLE") and "MergeTree" in stmt and "SETTINGS" not in stmt:
                stmt += " SETTINGS index_granularity = 128"
            s.query(stmt)


def _snapshots(s):
    """Create every snapshot view and wait for its first refresh."""
    for _, path in migrate.discover(DDL):
        for stmt in migrate.statements(path):
            if "MATERIALIZED VIEW" in stmt and "REFRESH" in stmt:
                s.query(stmt)
                view = stmt.split("EXISTS", 1)[1].split()[0]
                s.query(f"SYSTEM REFRESH VIEW {view}")
                s.query(f"SYSTEM WAIT VIEW {view}")


def _ih(cik, name, symbol, pe, shares, filed=None):
    filed = filed or (pe + timedelta(days=40))
    return f"({cik},'{name}','{symbol}','000000000','{symbol} INC','{pe}',{shares},{shares * 10},'{filed}')"


@pytest.fixture(scope="module")
def s():
    from chdb import session
    s = session.Session()
    s.query("DROP DATABASE IF EXISTS snapq")
    s.query("CREATE DATABASE snapq ENGINE = Atomic")
    s.query("USE snapq")
    _apply(s, "003_ownership.sql")

    rows = []
    # AAPL: 40 regular filers in Q1-Q3, five early ones in Q4 (not settled).
    for cik in range(1, 41):
        for i, pe in enumerate((Q1, Q2, Q3)):
            rows.append(_ih(cik, f"FUND {cik}", "AAPL", pe, 1000 * cik + (i + 1) * cik * cik))
    for cik in range(1, 6):
        rows.append(_ih(cik, f"FUND {cik}", "AAPL", Q4, 999))
    # Norges-style: files Q1 and Q3 only. Q3's AAPL is no new position.
    rows += [_ih(100, "NORGES", "MSFT", Q1, 50), _ih(100, "NORGES", "AAPL", Q3, 190_000)]
    # Files both quarters, AAPL in Q3 only: a new position.
    rows += [_ih(101, "NEWCO", "MSFT", Q2, 10), _ih(101, "NEWCO", "AAPL", Q3, 77_000)]
    # Files both quarters, AAPL in Q2 only: an exit.
    rows += [_ih(102, "EXITCO", "AAPL", Q2, 66_000), _ih(102, "EXITCO", "MSFT", Q3, 10)]
    # A 13F/A: the newest filing for Q3 wins, under its new name.
    rows += [_ih(103, "AMENDCO", "AAPL", Q2, 5_000),
             _ih(103, "AMENDCO", "AAPL", Q3, 1, Q3 + timedelta(days=20)),
             _ih(103, "AMENDCO LLC", "AAPL", Q3, 9_500, Q3 + timedelta(days=60))]
    # Has not filed Q3 yet: left out, not named as having sold everything.
    rows += [_ih(104, "LATECO", "AAPL", Q2, 88_000)]
    # MSFT: a few filers, so the "settled" quarter is chosen per symbol.
    for cik in range(1, 9):
        rows += [_ih(cik, f"FUND {cik}", "MSFT", Q2, 300 + cik), _ih(cik, f"FUND {cik}", "MSFT", Q3, 300 + 3 * cik)]
    # The bulk of the real table: other stocks, other filers.
    for sym in range(FILLER_SYMBOLS):
        for h in range(FILLER_HOLDERS):
            for pe in (Q1, Q2, Q3):
                rows.append(_ih(200 + h, f"FILLER {h}", f"F{sym}", pe, 1 + sym + h))
    s.query("INSERT INTO institutional_holdings (holder_cik, holder_name, symbol, cusip, issuer, "
            "period_end, shares, value, filed) VALUES " + ",".join(rows))
    _snapshots(s)
    return s


def _lit(v):
    if isinstance(v, list):
        return "[" + ",".join(_lit(x) for x in v) + "]"
    if isinstance(v, str):
        return "'" + v.replace("'", "\\'") + "'"
    return repr(v)


def _bind(sql, params):
    return re.sub(r"\{(\w+):[^{}]+\}", lambda m: _lit(params[m.group(1)]), sql)


def _run(s, sql, params):
    res = s.query(_bind(sql, params), "JSONEachRow")
    return [json.loads(ln) for ln in str(res).splitlines() if ln.strip()], res.storage_rows_read()


def _table_rows(s, table):
    return int(str(s.query(f"SELECT count() FROM {table}", "CSV")).strip())


# ── /holder-changes (DATA-P-03) ──────────────────────────────────────────────
HOLDER_CASES = [(sym, d, n) for sym in ("AAPL", "MSFT", "F7", "NOPE")
                for d in ("up", "down") for n in (3, 25)]


@pytest.mark.parametrize("symbol,direction,limit", HOLDER_CASES)
def test_holder_changes_answer_as_before(s, symbol, direction, limit):
    new, _ = _run(s, *queries.holder_changes(symbol, direction, limit))
    old, _ = _run(s, *_old_holder_changes(symbol, direction, limit))
    assert new == old


def test_the_holder_fixture_exercises_what_the_query_handles(s):
    """Guards the comparison above against passing on empty answers."""
    up, _ = _run(s, *queries.holder_changes("AAPL", "up", 25))
    down, _ = _run(s, *queries.holder_changes("AAPL", "down", 25))
    by = {r["name"]: r for r in up + down}
    assert {r["period"] for r in up} == {str(Q3)}
    assert by["NEWCO"]["held_now"] and not by["NEWCO"]["held_prior"]
    assert by["EXITCO"]["held_prior"] and not by["EXITCO"]["held_now"]
    assert by["AMENDCO LLC"]["shares_now"] == 9_500
    assert "NORGES" not in by and "LATECO" not in by


def test_holder_changes_read_only_the_symbols_rows(s):
    """The fixture's table holds 24,000 filler rows; AAPL's are 130."""
    _, new = _run(s, *queries.holder_changes("AAPL", "up", 3))
    _, old = _run(s, *_old_holder_changes("AAPL", "up", 3))
    table = _table_rows(s, "institutional_holdings")
    assert old >= table, "the old query read the whole table"
    assert new < table / 5, f"read {new} rows of {table}"
