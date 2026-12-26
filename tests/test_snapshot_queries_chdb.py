"""Universe-wide intermediates are read from snapshots, not rebuilt per request.

`/holder-changes` (DATA-P-03) scanned two whole 13F quarters across every
symbol to find the filers that reported both. Every `/v1/discover/*` feed
(DATA-P-04) rebuilt the settled 13F quarters, the primary listing of every
company and every company's market cap. `/peers` (DATA-P-05) computed every
company's latest market cap three times and every company's median gross
margin, with a window function, on each call. The intermediates now live in
refreshable materialized views (DDL 052+), recomputed by ClickHouse every 15
minutes. The answers must not change: each query is run here beside the SQL
it replaced, frozen below, on the same fixture.
"""
import json
import os
import re
import types
from datetime import date, timedelta

import pytest

chdb = pytest.importorskip("chdb")

from src.api import peer_lists, queries  # noqa: E402
from src.load import migrate  # noqa: E402
from src.transform import security_lines  # noqa: E402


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


_OLD_SETTLED = (
    "q AS (SELECT period_end, uniqExact(holder_cik) AS filers "
    "      FROM institutional_holdings WHERE period_end >= today() - 800 "
    "      GROUP BY period_end), "
    "settled AS (SELECT period_end FROM q "
    "      WHERE filers >= (SELECT max(filers) FROM q) / 2 "
    "      ORDER BY period_end DESC LIMIT 2)"
)
_OLD_LISTING = (
    "held AS (SELECT symbol, uniqExact(holder_cik) AS n FROM institutional_holdings "
    "      WHERE period_end = (SELECT max(period_end) FROM settled) GROUP BY symbol), "
    "profiles AS (SELECT cik, symbol, any(name) AS name, any(sector) AS sector "
    "      FROM company_profiles FINAL WHERE symbol != '' GROUP BY cik, symbol), "
    "listing AS (SELECT p.cik AS cik, "
    "      argMax(p.symbol, (h.n, position(p.symbol, '-') = 0, -length(p.symbol))) AS symbol, "
    "      argMax(p.name, h.n) AS name, argMax(p.sector, h.n) AS sector "
    "      FROM profiles AS p LEFT JOIN held AS h ON h.symbol = p.symbol GROUP BY p.cik)"
)
_OLD_MCAP = ("mcap AS (SELECT symbol, argMax(value, dt) AS mc FROM metric_values "
             "      WHERE metric = 'market_cap' GROUP BY symbol)")
_OLD_WITH = f"WITH {_OLD_SETTLED}, {_OLD_LISTING}, {_OLD_MCAP} "


def _old_quarters():
    return ("SELECT period_end, uniqExact(holder_cik) FROM institutional_holdings "
            "WHERE period_end >= today() - 400 GROUP BY period_end "
            "ORDER BY period_end DESC LIMIT 4"), {}


def _old_holder_flows(direction, min_cap, min_holders, limit, symbols=None):
    order = "DESC" if direction == "up" else "ASC"
    if symbols:
        where = "WHERE l.symbol IN {symbols:Array(String)} "
        params: dict = {"symbols": symbols, "lim": limit}
    else:
        where = ("WHERE prev.n >= {min_holders:UInt32} "
                 "  AND cur.n >= 0.6 * prev.n AND cur.n <= 1.75 * prev.n "
                 "  AND m.mc >= {min_cap:Float64} ")
        params = {"min_cap": min_cap, "min_holders": min_holders, "lim": limit}
    sql = _OLD_WITH + (
        ", h AS (SELECT symbol, period_end, uniqExact(holder_cik) AS n "
        "      FROM institutional_holdings "
        "      WHERE period_end IN (SELECT period_end FROM settled) AND symbol != '' "
        "      GROUP BY symbol, period_end), "
        "cur AS (SELECT symbol, n FROM h "
        "      WHERE period_end = (SELECT max(period_end) FROM settled)), "
        "prev AS (SELECT symbol, n FROM h "
        "      WHERE period_end = (SELECT min(period_end) FROM settled)) "
        "SELECT l.symbol, l.name, l.sector, prev.n, cur.n, "
        "       toInt64(cur.n) - toInt64(prev.n) AS d, m.mc, "
        "       (SELECT min(period_end) FROM settled), (SELECT max(period_end) FROM settled) "
        "FROM listing AS l "
        "INNER JOIN cur ON cur.symbol = l.symbol "
        "INNER JOIN prev ON prev.symbol = l.symbol "
        "LEFT JOIN mcap AS m ON m.symbol = l.symbol "
        + where +
        f"ORDER BY d {order} LIMIT {{lim:UInt32}}"
    )
    return sql, params


def _old_screen_fresh_and_with(sql):
    """`screen` as it was: its own `fresh` aggregate over every market cap."""
    return sql.replace(
        ", fresh AS (SELECT symbol FROM snap_market_cap WHERE last_dt >= today() - {stale:UInt16}) ",
        ", fresh AS (SELECT symbol FROM metric_values WHERE metric = 'market_cap' "
        "      GROUP BY symbol HAVING max(dt) >= today() - {stale:UInt16}) ")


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
FILLER_SYMBOLS, FILLER_HOLDERS = 200, 100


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
    # Sold out of AAPL and kept filing: one fewer AAPL manager in Q3.
    rows += [_ih(105, "SOLDCO", "AAPL", Q2, 12_000), _ih(105, "SOLDCO", "MSFT", Q3, 10)]
    # MSFT: a few filers, so the "settled" quarter is chosen per symbol.
    for cik in range(1, 9):
        rows += [_ih(cik, f"FUND {cik}", "MSFT", Q2, 300 + cik), _ih(cik, f"FUND {cik}", "MSFT", Q3, 300 + 3 * cik)]
    # The bulk of the real table: other stocks, other filers.
    # Each listed one gains or loses a distinct number of managers, so a
    # ranking by that change has no ties.
    for sym in range(FILLER_SYMBOLS):
        k = sym % 60
        d = 3 * (k - 30) if k < 30 else 3 * (k - 29)
        for pe, n in ((Q1, FILLER_HOLDERS), (Q2, FILLER_HOLDERS), (Q3, FILLER_HOLDERS + d)):
            for h in range(n):
                rows.append(_ih(200 + h, f"FILLER {h}", f"F{sym}", pe, 1 + sym + h))
    # JPM: its common stock is the primary listing, not the preferred with
    # the mis-scaled market cap; 30 managers hold JPM, two the preferred.
    for cik in range(1, 31):
        rows += [_ih(cik, f"FUND {cik}", "JPM", Q2, 50 + cik), _ih(cik, f"FUND {cik}", "JPM", Q3, 40 + 2 * cik)]
    for cik in (1, 2):
        rows += [_ih(cik, f"FUND {cik}", "JPM-PC", Q2, 5), _ih(cik, f"FUND {cik}", "JPM-PC", Q3, 5)]
    rows.append(_ih(31, "FUND 31", "JPM", Q3, 70))
    s.query("INSERT INTO institutional_holdings (holder_cik, holder_name, symbol, cusip, issuer, "
            "period_end, shares, value, filed) VALUES " + ",".join(rows))
    _discover_fixture(s)
    _snapshots(s)
    return s


def _d(days):
    return date.today() - timedelta(days=days)


SECTORS = ("Energy", "Health Care", "Industrials")


#: What security_lines reads to tell which lines trade (a bar's existence only).
_EOD_BARS = ("CREATE TABLE IF NOT EXISTS eod_bars (symbol String, dt Date, close Float64) "
             "ENGINE=MergeTree ORDER BY (symbol, dt)")


def _discover_fixture(s):
    _apply(s, "002_gold.sql", "004_lineage.sql", "006_company_profiles.sql",
           "009_company_profile_address.sql",
           "033_class_shares.sql",
           "014_activist_event_date.sql", "011_eightk_events.sql", "025_corporate_deals.sql",
           "030_eightk_classifications.sql", "031_eightk_securities.sql",
           "024_company_guidance.sql", "021_earnings_dates.sql")
    s.query(_EOD_BARS)
    prof = [("AAPL", 320193, "Apple Inc.", "3571", "Technology"),
            ("MSFT", 789019, "Microsoft Corp", "7372", "Technology"),
            ("JPM", 19617, "JPMorgan Chase", "6021", "Financials"),
            ("JPM-PC", 19617, "JPMorgan Chase", "6021", "Financials"),
            ("XOM", 34088, "Exxon Mobil", "2911", "Energy")]
    prof += [(f"F{i}", 1000 + i, f"Filler {i}", f"{2800 + i % 7}", SECTORS[i % 3]) for i in range(60)]
    s.query("INSERT INTO company_profiles (symbol, cik, name, sic, industry, sector, exchange, "
            "fiscal_year_end, fetched_at) VALUES " + ",".join(
                f"('{sy}',{ck},'{nm}','{sic}','Ind {sic}','{sec}','NYSE','1231',now())"
                for sy, ck, nm, sic, sec in prof))
    mv = []
    caps = {"AAPL": 3.5e12, "MSFT": 3.1e12, "JPM": 7e11, "JPM-PC": 9e15, "XOM": 4.6e11}
    caps.update({f"F{i}": 1e9 * (i + 1) for i in range(60)})
    for sym, cap in caps.items():
        stale = sym in ("XOM", "F3")              # stopped filing: last cap long ago
        recent = 200 if stale else 10
        mv += [(sym, "market_cap", _d(recent + 30 * k), "ttm", cap * (1 - 0.02 * k)) for k in range(12)]
        for k, pt in enumerate(("quarterly", "quarterly", "quarterly", "quarterly", "quarterly", "annual")):
            gm = 20 + (sum(map(ord, sym)) % 60) + k * 1.5
            mv.append((sym, "gross_margin", _d(recent + 91 * k), pt, gm))
        mv.append((sym, "pe_ratio", _d(recent), "ttm", 5 + (sum(map(ord, sym)) % 40)))
    # An annual-only filer keeps its latest annual margin; a NaN is no margin.
    mv = [r for r in mv if not (r[0] == "F20" and r[1] == "gross_margin" and r[3] == "quarterly")]
    mv.append(("F21", "gross_margin", _d(5), "quarterly", float("nan")))
    for i in range(0, 60, 2):
        mv.append((f"F{i}", "revenue_growth_yoy", _d(30), "ttm", 0.1))
    # The bulk of metric_values: other metrics, which no snapshot reads.
    for i in range(60):
        for k in range(40):
            mv.append((f"F{i}", "revenue", _d(10 + 91 * k), "quarterly", 1e6 * k))
    s.query("INSERT INTO metric_values (symbol, metric, dt, period_type, value, map_version) VALUES "
            + ",".join(f"('{a}','{b}','{c}','{d}',{e if e == e else 'nan'},'v1')" for a, b, c, d, e in mv))
    s.query("INSERT INTO insider_transactions (symbol, insider_name, insider_role, txn_date, code, "
            "shares, price, value, filed) VALUES "
            f"('AAPL','COOK TIM','CEO','{_d(5)}','P',100,200,20000,'{_d(4)}'),"
            f"('AAPL','LEVINSON A','Director','{_d(6)}','P',50,200,10000,'{_d(5)}'),"
            f"('JPM','DIMON J','CEO','{_d(7)}','P',1000,250,250000,'{_d(6)}'),"
            f"('JPM-PC','DIMON J','CEO','{_d(7)}','P',1000,250,250000,'{_d(6)}'),"
            f"('F5','BIG HOLDER','10% Owner','{_d(8)}','P',10,10,100,'{_d(7)}'),"
            f"('F6','SELLER','CFO','{_d(8)}','S',10,10,100,'{_d(7)}'),"
            f"('NONE','ODD','CEO','{_d(8)}','P',10,10,100,'{_d(7)}')")
    s.query("INSERT INTO activist_positions (symbol, filer_name, filing_type, pct_of_class, shares, "
            "event_date, filed) VALUES "
            f"('F7','ELLIOTT','13D',7.5,1000,'{_d(20)}','{_d(15)}'),"
            f"('F7','ELLIOTT','13D/A',9.1,1200,'{_d(12)}','{_d(10)}'),"
            f"('JPM-PC','VANGUARD','13G',8.0,9000,'{_d(30)}','{_d(25)}'),"
            f"('F8','BAD PARSE','13G',140,1,'{_d(30)}','{_d(25)}')")
    s.query("INSERT INTO eightk_events (symbol, cik, company, accession, filed, accepted_at, items, url, "
            "fetched_at) VALUES "
            f"('JPM',19617,'JPM','0001-26-1','{_d(3)}','{_d(3)} 16:05:00',"
            "'Results of Operations and Financial Condition · Financial Statements and Exhibits','u1',now()),"
            f"('JPM-PC',19617,'JPM','0001-26-1','{_d(3)}','{_d(3)} 16:05:00',"
            "'Results of Operations and Financial Condition · Financial Statements and Exhibits','u1',now()),"
            f"('F9',1009,'F9','0002-26-1','{_d(2)}','{_d(2)} 08:00:00','Other Events','u2',now())")
    s.query("INSERT INTO corporate_deals (symbol, cik, accession, filed, item, status, role, counterparty, "
            "agreement, consideration, consideration_basis, cash, form, evidence, url) VALUES "
            f"('MSFT',789019,'0003-26-1','{_d(9)}','1.01','signed','acquirer','Target Co','merger',"
            "1e9,'cash',1e9,'8-K','e','u3'),"
            f"('F10',1010,'0004-26-1','{_d(9)}','2.01','closed','target','Buyer Co','merger',"
            "NULL,'',NULL,'8-K','e','u4')")
    s.query("INSERT INTO eightk_classifications (accession, symbol, cik, filed, event_type, "
            "event_confidence, event_probabilities, has_guidance, issues_securities, price_relevance, "
            "price_relevance_confidence, model, questions, securities_kind, securities_confidence, headline) "
            "VALUES "
            f"('0005-26-1','F11',1011,'{_d(4)}','financing',0.9,'{{}}',0,0.9,3,0.8,'jev','q','at_the_market',0.9,'ATM'),"
            f"('0006-26-1','F12',1012,'{_d(4)}','spac',0.9,'{{}}',0,0.9,3,0.8,'jev','q','common_stock',0.9,'SPAC'),"
            f"('0007-26-1','F13',1013,'{_d(5)}','financing',0.9,'{{}}',0,0.2,3,0.8,'jev','q','convertible',0.9,'No')")
    s.query("INSERT INTO company_guidance (symbol, cik, accession, filed, metric, basis, scope, fiscal_year, "
            "fiscal_quarter, period_end, unit, low, high, prior_low, prior_high, evidence, url) VALUES "
            f"('MSFT',789019,'0008-26-1','{_d(6)}','revenue','','year',2027,0,'2027-06-30','USD',"
            "300,310,290,300,'e','u8'),"
            f"('F14',1014,'0009-26-1','{_d(6)}','eps','non-gaap','quarter',2026,4,'2026-12-31','USD',"
            "1.0,1.1,NULL,NULL,'e','u9')")
    _peers_fixture(s)
    s.query("INSERT INTO earnings_releases (symbol, cik, period_end, fiscal_period, released_at, "
            "release_date, session, form, accession, inferred_period, computed_at) VALUES "
            f"('JPM',19617,'{Q3}','Q','{_d(3)} 06:45:00','{_d(3)}','pre','8-K','0001-26-1',0,now()),"
            f"('JPM-PC',19617,'{Q3}','Q','{_d(3)} 06:45:00','{_d(3)}','pre','8-K','0001-26-1',0,now()),"
            f"('AAPL',320193,'{Q3}','Q','{_d(1)} 16:30:00','{_d(1)}','post','8-K','0010-26-1',0,now()),"
            f"('XOM',34088,'{Q3}','Q','{_d(2)} 07:00:00','{_d(2)}','pre','8-K','0011-26-1',0,now())")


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


def _vals(rows):
    """Rows as the routes read them: by position (generated names differ)."""
    return [list(r.values()) for r in rows]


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
    """The fixture's table holds 60,000 filler rows; AAPL's are 130."""
    _, new = _run(s, *queries.holder_changes("AAPL", "up", 3))
    _, old = _run(s, *_old_holder_changes("AAPL", "up", 3))
    table = _table_rows(s, "institutional_holdings")
    assert old >= table, "the old query read the whole table"
    assert new < table / 5, f"read {new} rows of {table}"


def test_holder_changes_are_on_one_share_basis_across_a_split(s):
    """NFLX split 10-for-1 in November 2025: every holder read as a buyer."""
    s.query("INSERT INTO institutional_holdings (holder_cik, holder_name, symbol, period_end, shares, filed) "
            "SELECT holder_cik, any(holder_name), 'SPLT', period_end, "
            f"       if(period_end >= '{Q3}', 10, 1) * 1000, max(filed) "
            "FROM institutional_holdings WHERE symbol = 'AAPL' GROUP BY holder_cik, period_end")
    kept, _ = _run(s, *queries.holder_changes("SPLT", "up", 100))
    stayed = [r for r in kept if r["held_now"] and r["held_prior"]]
    assert stayed, "without a recorded split the tenfold change stands"
    s.query(f"INSERT INTO corporate_actions (symbol, dt, kind, amount) VALUES ('SPLT', '{Q3 - timedelta(days=20)}', 'split', 10)")
    now, _ = _run(s, *queries.holder_changes("SPLT", "up", 100))
    assert not [r for r in now if r["held_now"] and r["held_prior"]]


def _peers_fixture(s):
    _apply(s, "019_fails_to_deliver.sql", "022_business_peers.sql", "023_business_peers_misfit.sql",
           "037_named_competitors.sql")
    s.query(_EOD_BARS)
    s.query("INSERT INTO fails_to_deliver (symbol, cusip, settlement_date, quantity, price, description) "
            f"VALUES ('F22','000000000','{_d(30)}',10,1,'UBS AG ETRACS NOTES')")
    old_build, build = "2026-10-01 00:00:00", "2026-10-25 00:00:00"
    s.query("INSERT INTO business_peers (symbol, peer, similarity, computed_at, code_misfit) VALUES "
            f"('F1','F8',0.81,'{build}',0),('F1','F9',0.77,'{build}',0),('F1','AAPL',0.52,'{build}',0),"
            f"('F1','F2',0.66,'{build}',0),('F1','F4',0.95,'{old_build}',0),"
            f"('F15','F16',0.5,'{build}',1),('F40','F1',0.7,'{build}',0)")
    s.query("INSERT INTO named_competitors (cik, competitor_cik, mentions, accession, filed, computed_at) VALUES "
            f"(1001,1015,4,'a','{_d(90)}','{build}'),(1001,1016,2,'a','{_d(90)}','{build}'),"
            f"(1030,1001,7,'b','{_d(90)}','{build}'),(1001,19617,1,'a','{_d(90)}','{build}'),"
            f"(1001,1017,9,'c','{_d(400)}','{old_build}')")


# ── /v1/discover/* (DATA-P-04) ───────────────────────────────────────────────
from src.api import discover  # noqa: E402

FEEDS = [
    ("insider_buys", dict(days=90, who="all", min_cap=0, min_buyers=1, min_value=0, sort="value", limit=50)),
    ("insider_buys", dict(days=90, who="officers", min_cap=1e12, min_buyers=2, min_value=0, sort="buyers", limit=5)),
    ("insider_buys", dict(days=90, who="holders", min_cap=0, min_buyers=1, min_value=0, sort="value", limit=5)),
    ("activist_stakes", dict(days=90, kind="all", min_cap=0, limit=50)),
    ("activist_stakes", dict(days=90, kind="13D", min_cap=5e9, limit=50)),
    ("events", dict(days=30, min_cap=0, limit=50)),
    ("deals", dict(days=30, min_cap=0, limit=50)),
    ("dilution", dict(days=30, min_cap=0, kinds=list(discover.DILUTIVE), min_confidence=0.5, limit=50)),
    ("sectors", dict()),
    ("guidance_changes", dict(days=30, limit=50)),
    ("recent_releases", dict(days=30, min_cap=0, limit=50)),
    ("recent_releases", dict(days=30, min_cap=1e12, limit=1)),
]


@pytest.mark.parametrize("name,kw", FEEDS, ids=[f"{n}-{i}" for i, (n, _) in enumerate(FEEDS)])
def test_a_feed_answers_as_before(s, name, kw):
    sql, params = getattr(discover, name)(**kw)
    assert sql.startswith(discover._WITH)
    old_sql = _OLD_WITH + sql[len(discover._WITH):]
    new, _ = _run(s, sql, params)
    old, _ = _run(s, old_sql, params)
    assert _vals(new) == _vals(old)


FLOWS = [dict(direction="up", min_cap=0, min_holders=1, limit=50),
         dict(direction="down", min_cap=0, min_holders=1, limit=50),
         dict(direction="up", min_cap=2e10, min_holders=20, limit=3),
         dict(direction="up", min_cap=0, min_holders=0, limit=50, symbols=["AAPL", "JPM", "NOPE"])]


@pytest.mark.parametrize("kw", FLOWS)
def test_holder_flows_answer_as_before(s, kw):
    new, _ = _run(s, *discover.holder_flows(**kw))
    old, _ = _run(s, *_old_holder_flows(**kw))
    assert _vals(new) == _vals(old)


def test_quarters_answer_as_before(s):
    assert _vals(_run(s, *discover.quarters())[0]) == _vals(_run(s, *_old_quarters())[0])


SCREENS = [dict(filters=[], columns=[], order_by="market_cap", desc=True, min_cap=0, sector=None,
                limit=50, offset=0),
           dict(filters=[("gross_margin", "gt", 30.0)], columns=["pe_ratio"], order_by="pe_ratio",
                desc=False, min_cap=1e9, sector="Energy", limit=10, offset=2)]


@pytest.mark.parametrize("kw", SCREENS)
def test_screen_answers_as_before(s, kw):
    sql, params, _ = discover.screen(**kw)
    assert sql.startswith(discover._WITH)
    old_sql = _old_screen_fresh_and_with(_OLD_WITH + sql[len(discover._WITH):])
    assert "snap_" not in old_sql
    new, _ = _run(s, sql, params)
    old, _ = _run(s, old_sql, params)
    assert _vals(new) == _vals(old)


def test_the_discover_fixture_exercises_what_the_feeds_handle(s):
    """Guards the comparisons above against passing on empty answers."""
    buys, _ = _run(s, *discover.insider_buys(90, "all", 0, 1, 0, "value", 50))
    assert [r["l.symbol"] for r in buys] == ["JPM", "AAPL", "F5"]
    assert buys[0]["trades"] == 1, "one Form 4 under two tickers counts once"
    flows, _ = _run(s, *discover.holder_flows("up", 0, 1, 500))
    assert {r["l.symbol"] for r in flows} >= {"JPM", "AAPL", "F29"}
    assert "F0" not in {r["l.symbol"] for r in flows}, "a collapse in holders is a remapping"
    assert {(r["prev.n"], r["cur.n"]) for r in flows if r["l.symbol"] == "JPM"} == {(30, 31)}
    sql, params, _ = discover.screen([], [], "market_cap", True, 0, None, 50, 0)
    syms = [r["l.symbol"] for r in _run(s, sql, params)[0]]
    assert syms[:3] == ["AAPL", "MSFT", "JPM"]
    assert "JPM-PC" not in syms and "XOM" not in syms and "F3" not in syms
    rel, _ = _run(s, *discover.recent_releases(30, 0, 50))
    assert [r["l.symbol"] for r in rel] == ["AAPL", "XOM", "JPM"], "one release per company"
    assert len(_run(s, *discover.quarters())[0]) == 4


@pytest.mark.parametrize("name,kw", [FEEDS[0], FEEDS[5], FEEDS[8]], ids=["buys", "events", "sectors"])
def test_a_feed_reads_no_13f_holdings_or_market_cap_history(s, name, kw):
    """Each feed rebuilt the 13F quarters and every market cap from the raw
    tables; the fixture holds 60,000 filler 13F rows."""
    sql, params = getattr(discover, name)(**kw)
    _, new = _run(s, sql, params)
    _, old = _run(s, _OLD_WITH + sql[len(discover._WITH):], params)
    table = _table_rows(s, "institutional_holdings")
    assert old > table
    assert new < table / 5, f"read {new} rows"


# ── /peers (DATA-P-05) ───────────────────────────────────────────────────────
#: Common stock only, in the old reads as in the new (security_lines). The
#: filter reads snapshots of its own, which the swap leaves alone.
_COMMON = f" AND symbol NOT IN ({security_lines.NON_COMMON_SQL})"
#: Priced lately, or the subject itself (PEER_CAP_DAYS), likewise in both.
_LATELY = f" HAVING max(dt) >= today() - {queries.PEER_CAP_DAYS} OR symbol = {{symbol:String}}"
_OLD_CAPS = ("caps AS (SELECT symbol, argMax(value, dt) AS mcap FROM metric_values "
             f"WHERE metric = 'market_cap'{_COMMON} GROUP BY symbol{_LATELY})")
_OLD_PEERS_CAPS = ("caps AS ("
                   "    SELECT symbol, argMax(value, dt) AS mcap FROM metric_values "
                   f"    WHERE metric = 'market_cap'{_COMMON} GROUP BY symbol{_LATELY}"
                   ")")
_OLD_GMS = (
    "gms AS ("
    "    SELECT symbol, if(countIf(period_type = 'quarterly') > 0, "
    "             quantileExactIf(0.5)(value, period_type = 'quarterly' AND rn <= 4), "
    "             argMaxIf(value, dt, period_type = 'annual')) AS gm "
    "    FROM (SELECT symbol, dt, period_type, value, "
    "                 row_number() OVER (PARTITION BY symbol, period_type ORDER BY dt DESC) AS rn "
    "          FROM metric_values WHERE metric = 'gross_margin' AND isFinite(value)) "
    "    GROUP BY symbol"
    ")")
_NEW_CAPS = queries._caps(queries.LEFT_OUT.non_common)
_NEW_GMS = "gms AS (SELECT symbol, gm FROM snap_gross_margin)"


def _old_sql(sql, *swaps):
    """The query as it was: each snapshot read swapped back for the aggregate
    it replaced (the rest of the query did not change)."""
    for new, old in swaps:
        assert sql.count(new) == 1, new
        sql = sql.replace(new, old)
    assert "snap_" not in sql.replace(security_lines.NON_COMMON_SQL, "")
    return sql


PEER_SUBJECTS = ["F1", "F20", "F21", "AAPL", "JPM", "XOM", "NOPE"]


@pytest.mark.parametrize("symbol", PEER_SUBJECTS)
def test_peers_answer_as_before(s, symbol):
    sql, params = queries.peers(symbol, 30)
    old = _old_sql(sql, (_NEW_CAPS, _OLD_PEERS_CAPS), (_NEW_GMS, _OLD_GMS))
    if symbol == "NOPE":   # no profile: both fail on the empty `me`, as before
        for q in (sql, old):
            with pytest.raises(Exception, match="Scalar subquery returned empty"):
                _run(s, q, params)
        return
    assert _vals(_run(s, sql, params)[0]) == _vals(_run(s, old, params)[0])


@pytest.mark.parametrize("symbol,own_cap", [("F1", 2e9), ("F1", None), ("F40", 4.1e10), ("NOPE", None)])
@pytest.mark.parametrize("name", ["business_peers", "named_competitors"])
def test_description_and_named_peers_answer_as_before(s, name, symbol, own_cap):
    sql, params = getattr(queries, name)(symbol, own_cap=own_cap)
    old = _old_sql(sql, (_NEW_CAPS, _OLD_CAPS))
    assert _vals(_run(s, sql, params)[0]) == _vals(_run(s, old, params)[0])


def test_the_peers_fixture_exercises_what_the_queries_handle(s):
    """Guards the comparisons above against passing on empty answers."""
    rows, _ = _run(s, *queries.peers("F1", 30))
    syms = [r["symbol"] for r in rows]
    assert len(syms) >= 20 and "F1" not in syms and "F22" not in syms and "F15" not in syms
    assert {"F20", "F21"} <= set(syms)
    biz, _ = _run(s, *queries.business_peers("F1", own_cap=2e9))
    assert [r["symbol"] for r in biz] == ["F8", "F9", "F2", "AAPL"], "the newest build only"
    named, _ = _run(s, *queries.named_competitors("F1", own_cap=2e9))
    # named first, then namers; the old build's F17 is gone
    # JPMorgan's common, not its preferred JPM-PC at a common-share market cap
    # 13x the common's (security_lines).
    assert [r["symbol"] for r in named] == ["F15", "F16", "JPM", "F30"]


def test_peers_read_one_row_per_company_not_its_history(s):
    """Each company holds twelve market caps and six margins here; in the
    table they are its whole filing history."""
    sql, params = queries.peers("F1", 30)
    old = _old_sql(sql, (_NEW_CAPS, _OLD_PEERS_CAPS), (_NEW_GMS, _OLD_GMS))
    # Without the common-stock filter, which reads the same rows in both.
    where = f"symbol NOT IN ({security_lines.NON_COMMON_SQL}) AND "
    sql, old = (q.replace(_COMMON, "").replace(where, "") for q in (sql, old))
    _, new_read = _run(s, sql, params)
    _, old_read = _run(s, old, params)
    assert new_read < old_read / 2, (new_read, old_read)


# ── /peers with the left-out lists kept in memory (peer_lists) ───────────────
def _no_ties(sql):
    """Equally near peers come in any order, run to run, in the old query and
    the new (F0 and F35 are both six times F5's size): break ties by symbol."""
    return sql.replace("LIMIT {lim:", ", symbol LIMIT {lim:")


class _CH:
    """clickhouse-connect's query over the chdb session, counting the reads."""

    def __init__(self, s):
        self.s, self.sqls = s, []

    def query(self, sql, parameters=None):
        self.sqls.append(sql)
        return types.SimpleNamespace(result_rows=[
            tuple(r.values()) for r in _run(self.s, _no_ties(sql), parameters or {})[0]])


@pytest.fixture
def kept(s):
    peer_lists.reset()
    yield peer_lists.get(_CH(s))
    peer_lists.reset()


ALL_SUBJECTS = ["AAPL", "MSFT", "JPM", "JPM-PC", "XOM"] + [f"F{i}" for i in range(60)]


def test_the_kept_lists_hold_what_each_query_worked_out(kept):
    """Guards the comparison below: each list leaves something out."""
    assert (kept.non_common, kept.notes, kept.misfits) == ("'JPM-PC'", "'F22'", "'F15'")


def test_every_companys_peers_are_the_same_with_the_kept_lists(s, kept):
    """The default form is the query as it was, its lists worked out inside it."""
    for symbol in ALL_SUBJECTS:
        for build, kw in ((queries.peers, {}), (queries.business_peers, {"own_cap": 2e9}),
                          (queries.named_competitors, {"own_cap": 2e9})):
            sqls = build(symbol, 50, **kw), build(symbol, 50, left_out=kept, **kw)
            old, new = (_run(s, _no_ties(sql), params)[0] for sql, params in sqls)
            assert new == old, (build.__name__, symbol)


def test_the_peers_route_answers_the_same_and_works_the_lists_out_once(s, monkeypatch):
    from src.api.routes import data

    subjects = ["F1", "F20", "F40", "AAPL", "JPM", "XOM"]
    with monkeypatch.context() as m:
        m.setattr(peer_lists, "get", lambda client: queries.LEFT_OUT)
        old = [data.peers(symbol=x, limit=10, plan=None, client=_CH(s)) for x in subjects]
    peer_lists.reset()
    ch = _CH(s)
    new = [data.peers(symbol=x, limit=10, plan=None, client=ch) for x in subjects]
    peer_lists.reset()
    assert new == old
    assert [len(r["peers"]) for r in new] == [10, 10, 10, 1, 0, 10]
    assert [ch.sqls.count(q) for q in queries.LEFT_OUT_READS] == [1, 1, 1]
    assert sum("fails_to_deliver" in q for q in ch.sqls) == 1


def test_empty_lists_leave_nothing_out(s):
    none = queries.LeftOut(*[peer_lists._literals([])] * 3)
    syms = {r["symbol"] for r in _run(s, *queries.peers("F1", 60, left_out=none))[0]}
    assert {"F15", "F22"} <= syms


def test_a_company_whose_market_cap_is_old_is_nobodys_peer(s):
    """XOM and F3 were last priced 200 days ago: gone, or no longer traded.
    F3 ranked beside F1 on that cap. Asked for itself, F3 still gets peers of
    its last known size."""
    syms = [r["symbol"] for r in _run(s, *queries.peers("F1", 60))[0]]
    assert "F6" in syms and not {"F3", "XOM"} & set(syms)
    own = [r["symbol"] for r in _run(s, *queries.peers("F3", 60))[0]]
    assert "F3" not in own and own.index("F4") < own.index("F59")


def test_a_company_priced_only_at_quarter_ends_stays_a_peer(s):
    """Its newest price is the last 13F quarter end until the next one's
    filings are in: 137 days, and up to a week for the job that reads them."""
    for age, listed in ((144, True), (queries.PEER_CAP_DAYS + 1, False)):
        view = f"(SELECT 'F6' AS symbol, 7e9 AS mcap, today() - {age} AS last_dt)"
        sql, params = queries.business_peers("F1", own_cap=2e9)
        caps = queries._caps(queries.LEFT_OUT.non_common)
        found = _run(s, f"WITH {caps.replace('snap_market_cap', view)} SELECT symbol FROM caps", params)[0]
        assert bool(found) is listed, age
