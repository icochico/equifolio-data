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
