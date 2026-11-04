"""A fiscal fourth quarter's per-share figures: the release printed them, the
10-K never does, and its arithmetic must not outrank them."""
from __future__ import annotations

import json

import pytest

chdb = pytest.importorskip("chdb")

from src.ingest import flash_results as FR  # noqa: E402

_FIN = ("CREATE TABLE financials_std (symbol String, cik UInt64, statement String, period_end Date, "
        "period_type String, fy UInt16, fp String, field String, value Float64, filed Date, "
        "map_version String DEFAULT '', ingested_at DateTime DEFAULT now(), tag String DEFAULT '', "
        "first_filed Date) ENGINE=ReplacingMergeTree(ingested_at) "
        "ORDER BY (symbol, statement, period_end, period_type, field, filed)")


def _r(sym, pe, pt, field, v, filed, tag):
    return (f"('{sym}',723125,'income','{pe}','{pt}',2026,'Q4','{field}',{v},'{filed}','',now(),"
            f"'{tag}','{filed}')")


@pytest.fixture()
def s():
    from chdb import session
    s = session.Session()
    s.query("DROP DATABASE IF EXISTS relq4")
    s.query("CREATE DATABASE relq4 ENGINE = Atomic")
    s.query("USE relq4")
    s.query(_FIN)
    s.query("INSERT INTO financials_std VALUES " + ",".join([
        # MU fiscal 2026: the release's 32.87 on 30 September, then the 10-K's
        # year less three quarters, 32.99, on 9 October.
        _r("MU", "2026-09-03", "annual", "eps_diluted", 74.33, "2026-10-09", "EarningsPerShareDiluted"),
        _r("MU", "2026-09-03", "quarterly", "eps_diluted", 32.87, "2026-09-30", "8-K:0000723125-26-000018"),
        _r("MU", "2026-09-03", "quarterly", "eps_diluted", 32.99, "2026-10-09", "EarningsPerShareDiluted-Q1..Q3"),
        # Net income is a flow the 10-K's arithmetic states exactly: untouched.
        _r("MU", "2026-09-03", "quarterly", "net_income", 37.7e9, "2026-09-30", "8-K:0000723125-26-000018"),
        _r("MU", "2026-09-03", "quarterly", "net_income", 37.6e9, "2026-10-09", "NetIncomeLoss"),
        # A mid-year quarter: its 10-Q restates the release, and the 10-Q wins.
        _r("MU", "2026-05-28", "quarterly", "eps_diluted", 24.60, "2026-06-25", "8-K:0000723125-26-000011"),
        _r("MU", "2026-05-28", "quarterly", "eps_diluted", 24.67, "2026-07-01", "EarningsPerShareDiluted"),
    ]))
    return s


def _latest(s, pe, field):
    out = str(s.query(
        "SELECT argMax(value, filed) AS v, argMax(first_filed, filed) AS ff FROM financials_std "
        f"WHERE symbol = 'MU' AND period_type = 'quarterly' AND period_end = '{pe}' AND field = '{field}'",
        "JSONEachRow")).strip()
    return json.loads(out)


def test_the_releases_fourth_quarter_eps_outranks_the_years_arithmetic(s):
    s.query(FR.RELEASE_FOURTH_QUARTER_SQL)
    got = _latest(s, "2026-09-03", "eps_diluted")
    assert got["v"] == 32.87
    assert got["ff"] == "2026-09-30", "public from the release, not from the copy"


def test_only_per_share_figures_and_only_fourth_quarters(s):
    s.query(FR.RELEASE_FOURTH_QUARTER_SQL)
    assert _latest(s, "2026-09-03", "net_income")["v"] == 37.6e9
    assert _latest(s, "2026-05-28", "eps_diluted")["v"] == 24.67


def test_running_it_again_adds_nothing(s):
    s.query(FR.RELEASE_FOURTH_QUARTER_SQL)
    n = str(s.query("SELECT count() FROM financials_std", "CSV")).strip()
    s.query(FR.RELEASE_FOURTH_QUARTER_SQL)
    assert str(s.query("SELECT count() FROM financials_std", "CSV")).strip() == n
