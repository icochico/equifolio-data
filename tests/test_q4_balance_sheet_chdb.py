"""Fiscal Q4 in the metric engine: its balance sheet is filed only in the 10-K.

Costco's year ended 2026-08-30; the 10-K files that date's balance sheet as
annual rows, and the quarterly row carried income (the derived Q4) but no
equity, assets or debt until the next 10-Q repeated them. ROE/ROA/ROCE/ROIC
read null for the quarter and the Piotroski signals scored 0.
"""
from __future__ import annotations

import json

import pytest

chdb = pytest.importorskip("chdb")

from src.load import compute as C  # noqa: E402
from executors import EXECUTORS  # noqa: E402  (compute puts metrics/engine on sys.path)

_DDL = [
    "CREATE TABLE financials_std (symbol String, period_end Date, period_type String, "
    "field String, value Float64, filed Date, first_filed Date DEFAULT filed, tag String DEFAULT '') "
    "ENGINE=MergeTree ORDER BY (symbol, period_end, field, filed)",
    "CREATE TABLE corporate_actions (symbol String, dt Date, kind String, amount Float64, "
    "ingested_at DateTime DEFAULT now()) ENGINE=ReplacingMergeTree(ingested_at) ORDER BY (symbol, dt, kind)",
]

_Q = [("2025-11-23", "2025-12-18"), ("2026-02-15", "2026-03-12"), ("2026-05-10", "2026-06-04")]


@pytest.fixture(scope="module")
def sess():
    from chdb import session as chs
    s = chs.Session()
    s.query("DROP DATABASE IF EXISTS q4bs")
    s.query("CREATE DATABASE q4bs ENGINE = Atomic")
    s.query("USE q4bs")
    for ddl in _DDL:
        s.query(ddl)
    rows = []

    def r(pe, pt, f, v, filed):
        rows.append(f"('COST','{pe}','{pt}','{f}',{v},'{filed}')")

    for pe, filed in _Q:
        for f, v in (("revenue", 1000), ("net_income", 100), ("stockholders_equity", 2000),
                     ("total_assets", 5000), ("current_liabilities", 1000)):
            r(pe, "quarterly", f, v, filed)
        r(pe, "quarterly", "debt_current", 50, filed)
    # Fiscal Q4: income derived (quarterly rows), balance sheet only annual.
    r("2026-08-30", "quarterly", "revenue", 1000, "2026-10-07")
    r("2026-08-30", "quarterly", "net_income", 100, "2026-10-07")
    r("2026-08-30", "annual", "revenue", 4000, "2026-10-07")
    r("2026-08-30", "annual", "net_income", 400, "2026-10-07")
    r("2026-08-30", "annual", "stockholders_equity", 2000, "2026-10-07")
    r("2026-08-30", "annual", "total_assets", 5000, "2026-10-07")
    r("2026-08-30", "annual", "current_liabilities", 1000, "2026-10-07")
    # A quarter that filed its own balance sheet keeps it over an annual figure.
    r("2026-05-10", "annual", "stockholders_equity", 9999, "2026-10-07")
    s.query("INSERT INTO financials_std (symbol, period_end, period_type, field, value, filed) VALUES "
            + ",".join(rows))
    s.query(f"CREATE VIEW facts_wide AS {C._facts_wide_sql(C.R.load())}")
    s.query("CREATE VIEW financials_q AS SELECT * FROM facts_wide WHERE period_type = 'quarterly'")
    yield s
    s.close()


def _q(s, sql):
    out = str(s.query(sql, "JSONEachRow")).strip()
    return [json.loads(ln) for ln in out.splitlines()] if out else []


def test_fiscal_q4_quarterly_row_takes_the_10k_balance_sheet(sess):
    r = _q(sess, "SELECT stockholders_equity, total_assets, revenue FROM financials_q "
                 "WHERE period_end = '2026-08-30'")[0]
    assert r["stockholders_equity"] == 2000
    assert r["total_assets"] == 5000
    assert r["revenue"] == 1000          # flows stay the quarter's own


def test_a_quarter_with_its_own_balance_sheet_keeps_it(sess):
    r = _q(sess, "SELECT stockholders_equity FROM financials_q WHERE period_end = '2026-05-10'")[0]
    assert r["stockholders_equity"] == 2000


def test_annual_row_is_unchanged(sess):
    r = _q(sess, "SELECT revenue, stockholders_equity FROM facts_wide "
                 "WHERE period_end = '2026-08-30' AND period_type = 'annual'")[0]
    assert r["revenue"] == 4000 and r["stockholders_equity"] == 2000


def test_roe_is_computed_at_fiscal_q4(sess):
    rows = _q(sess, f"SELECT period_end, roe FROM ({EXECUTORS['roe']()}) WHERE period_end = '2026-08-30'")
    assert rows[0]["roe"] == pytest.approx(20.0)   # 400 / 2000


def test_a_missing_denominator_is_null_not_nan(sess):
    # Missing is unknown (NULL, so readers fall back to the prior period);
    # NaN stays reserved for a base that is <= 0 (not meaningful).
    rows = _q(sess, "SELECT isNull(roe) AS missing FROM (" + EXECUTORS["roe"]().replace(
        "FROM financials_q", "FROM (SELECT * REPLACE (if(period_end = '2026-08-30', NULL, "
        "stockholders_equity) AS stockholders_equity) FROM financials_q)") + ") "
        "WHERE period_end = '2026-08-30'")
    assert rows[0]["missing"] == 1
