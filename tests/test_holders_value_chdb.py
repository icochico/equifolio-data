"""A filer's value off by a unit (thousands for dollars) must not rank it.

Banque Cantonale Vaudoise reported 8,907 CRDO shares at $2.42bn — a value
1,000x its shares at the quarter's price — and the list put it second, above
Vanguard's 8.2M shares.
"""
import json

import pytest

chdb = pytest.importorskip("chdb")

from src.api import queries  # noqa: E402


@pytest.fixture(scope="module")
def s():
    from chdb import session
    s = session.Session()
    s.query("DROP DATABASE IF EXISTS holdv")
    s.query("CREATE DATABASE holdv ENGINE = Atomic")
    s.query("USE holdv")
    s.query("CREATE TABLE institutional_holdings (holder_cik UInt64, holder_name LowCardinality(String), "
            "symbol LowCardinality(String), cusip FixedString(9), issuer String, period_end Date, "
            "shares Float64, value Float64, filed Date, ingested_at DateTime DEFAULT now()) "
            "ENGINE = ReplacingMergeTree(ingested_at) ORDER BY (symbol, period_end, holder_cik)")
    rows = [(1, "VANGUARD", 8.22e6, 8.22e6 * 272.0), (2, "BCV", 8907.0, 8907.0 * 272.0 * 1000),
            (3, "BLACKROCK", 7.1e6, 7.1e6 * 272.0), (4, "SMALL", 1e5, 1e5 * 272.0)]
    s.query("INSERT INTO institutional_holdings (holder_cik, holder_name, symbol, cusip, issuer, period_end, "
            "shares, value, filed) VALUES " + ",".join(
                f"({c},'{n}','CRDO','000000000','CREDO','2026-06-30',{sh},{v},'2026-08-14')" for c, n, sh, v in rows))
    s.query("CREATE TABLE corporate_actions (symbol String, dt Date, kind String, amount Float64, "
            "ingested_at DateTime DEFAULT now()) ENGINE=ReplacingMergeTree(ingested_at) ORDER BY (symbol, dt, kind)")
    s.query("CREATE TABLE snap_13f_reporters ENGINE=MergeTree ORDER BY (period_end, holder_cik) AS "
            "SELECT DISTINCT period_end, holder_cik FROM institutional_holdings WHERE shares > 0")
    return s


def _run(s, sql, params):
    for k, v in params.items():
        sql = sql.replace("{" + k + ":String}", f"'{v}'").replace("{" + k + ":UInt32}", str(v))
    return [json.loads(l) for l in str(s.query(sql, "JSONEachRow")).splitlines() if l.strip()]


def test_holders_rank_by_shares_not_by_a_misreported_value(s):
    out = _run(s, *queries.holders("CRDO", 3))
    assert [r["holder_name"] for r in out] == ["VANGUARD", "BLACKROCK", "SMALL"]


def test_a_value_far_off_the_quarters_price_is_restated(s):
    out = {r["holder_name"]: r for r in _run(s, *queries.holders("CRDO", 10))}
    assert out["BCV"]["value"] == pytest.approx(8907.0 * 272.0)
    assert out["VANGUARD"]["value"] == pytest.approx(8.22e6 * 272.0)


@pytest.fixture(scope="module")
def q():
    """Two quarters of a stock that split 2-for-1 between them, held by:
    1 KEEPS (filed both), 2 BUYS (filed March without it), 3 ALTERNATE (files
    June only), 4 SELLS."""
    from chdb import session
    s = session.Session()
    s.query("DROP DATABASE IF EXISTS holdq")
    s.query("CREATE DATABASE holdq ENGINE = Atomic")
    s.query("USE holdq")
    s.query("CREATE TABLE institutional_holdings (holder_cik UInt64, holder_name LowCardinality(String), "
            "symbol LowCardinality(String), cusip FixedString(9), issuer String, period_end Date, "
            "shares Float64, value Float64, filed Date, ingested_at DateTime DEFAULT now()) "
            "ENGINE = ReplacingMergeTree(ingested_at) ORDER BY (symbol, period_end, holder_cik)")
    s.query("CREATE TABLE corporate_actions (symbol String, dt Date, kind String, amount Float64, "
            "ingested_at DateTime DEFAULT now()) ENGINE=ReplacingMergeTree(ingested_at) ORDER BY (symbol, dt, kind)")
    s.query("INSERT INTO corporate_actions (symbol, dt, kind, amount) VALUES ('ABC','2026-05-15','split',2)")
    mar, jun = ("2026-03-31", "2026-05-14"), ("2026-06-30", "2026-08-14")
    rows = [(1, "KEEPS", "ABC", *mar, 100, 2000), (1, "KEEPS", "ABC", *jun, 200, 2000), (1, "KEEPS", "XYZ", *jun, 10, 6000),
            (2, "BUYS", "XYZ", *mar, 5, 3000), (2, "BUYS", "ABC", *jun, 150, 1500),
            (3, "ALTERNATE", "ABC", *jun, 120, 1200),
            (4, "SELLS", "ABC", *mar, 100, 2000), (4, "SELLS", "ABC", *jun, 100, 1000),
            (5, "ALSO", "ABC", *mar, 40, 800), (5, "ALSO", "ABC", *jun, 80, 800),
            (6, "WITHHOLDS", "ABC", *mar, 900, 18000), (6, "WITHHOLDS", "", *jun, 0, 0)]
    ins = ("INSERT INTO institutional_holdings (holder_cik, holder_name, symbol, cusip, issuer, period_end, "
           "filed, shares, value, ingested_at) VALUES ")
    s.query(ins + ",".join(f"({c},'{n}','{y}','000000000','I','{p}','{f}',{sh},{v},'2026-08-15 00:00:00')"
                           for c, n, y, p, f, sh, v in rows))
    # The same filing read again, its value put right: same `filed`, later read.
    s.query("SYSTEM STOP MERGES")
    s.query(ins + "(1,'KEEPS','XYZ','000000000','I','2026-06-30','2026-08-14',10,18000,'2026-12-22 00:00:00')")
    s.query("CREATE TABLE snap_13f_reporters ENGINE=MergeTree ORDER BY (period_end, holder_cik) AS "
            "SELECT DISTINCT period_end, holder_cik FROM institutional_holdings WHERE shares > 0")
    return s


def test_a_holder_is_set_against_its_own_prior_quarter(q):
    out = {r["holder_name"]: r for r in _run(q, *queries.holders("ABC", 10))}
    # On this quarter's share basis: the split doubled every count.
    assert out["KEEPS"]["shares_prior"] == 200
    assert out["SELLS"]["shares_prior"] == 200
    assert out["BUYS"]["shares_prior"] == 0, "filed for March, without this stock"
    assert out["ALTERNATE"]["shares_prior"] is None, "filed nothing for March: no telling"
    assert {(r["period"], r["prior_period"], r["filers"]) for r in out.values()} == {("2026-06-30", "2026-03-31", 5)}


def test_a_holders_weight_is_of_its_own_book_as_last_read(q):
    out = {r["holder_name"]: r for r in _run(q, *queries.holders("ABC", 10))}
    assert out["KEEPS"]["portfolio_pct"] == pytest.approx(10.0)   # 2,000 of 2,000 + 18,000
    assert out["BUYS"]["portfolio_pct"] == pytest.approx(100.0)


def test_the_first_quarter_on_file_has_no_prior(q):
    q.query("INSERT INTO institutional_holdings (holder_cik, holder_name, symbol, cusip, issuer, period_end, filed, "
            "shares, value) VALUES (1,'KEEPS','NEW','000000000','I','2026-06-30','2026-08-14',5,50)")
    [r] = _run(q, *queries.holders("NEW", 10))
    assert r["shares_prior"] is None and r["prior_period"] is None


def test_a_blank_list_is_not_a_sale_of_everything(q):
    """Norges Bank's September 2026 table was one row, "NA", under a cover of
    1,490 confidential positions: it read as the largest seller of every stock."""
    sold = _run(q, *queries.holder_changes("ABC", "down", 10))
    assert "WITHHOLDS" not in {r["name"] for r in sold}
