"""Compute layer end-to-end in ClickHouse (chdb): financials_std -> metric_values.

Loads two companies' quarterly fundamentals, runs materialize(), and checks that
auto metrics, window executors, and cross-sectional scores all land with correct
values. Skips where chdb isn't installed.
"""
from __future__ import annotations

import pytest

chdb = pytest.importorskip("chdb")

from src.load import compute  # noqa: E402

QUARTERS = ["2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31"]

# constant quarterly facts; AAA is the stronger business, BBB the weaker one.
FACTS = {
    "AAA": dict(revenue=1000, cost_of_revenue=600, gross_profit=400, operating_income=250,
                net_income=200, total_assets=5000, stockholders_equity=2000,
                operating_cash_flow=300, capex=50, interest_expense=10, pretax_income=240,
                income_tax_expense=40, debt_current=100, debt_noncurrent=900,
                cash_and_equivalents=500),
    "BBB": dict(revenue=1000, cost_of_revenue=800, gross_profit=200, operating_income=100,
                net_income=50, total_assets=8000, stockholders_equity=1500,
                operating_cash_flow=120, capex=70, interest_expense=30, pretax_income=70,
                income_tax_expense=20, debt_current=300, debt_noncurrent=2000,
                cash_and_equivalents=200),
}

_DDL = [
    "CREATE TABLE financials_std (symbol String, period_end Date, period_type String, "
    "field String, value Float64, filed Date) ENGINE=MergeTree ORDER BY (symbol, period_end, field, filed)",
    "CREATE TABLE eod_bars (symbol String, dt Date, close Float64, adj_close Float64, "
    "high Float64, low Float64, volume Float64) ENGINE=MergeTree ORDER BY (symbol, dt)",
    "CREATE TABLE metric_values (symbol String, metric String, dt Date, period_type String, "
    "value Float64) ENGINE=MergeTree ORDER BY (metric, symbol, dt)",
]


class _Client:
    def __init__(self, sess):
        self.sess = sess

    def command(self, sql):
        self.sess.query(sql)


def _fixture_rows() -> str:
    rows = []
    for sym, facts in FACTS.items():
        for q in QUARTERS:
            for field, val in facts.items():
                rows.append(f"('{sym}','{q}','quarterly','{field}',{val},'{q}')")
    return ",".join(rows)


def test_materialize_produces_metrics_and_scores():
    from chdb import session as chs

    sess = chs.Session()
    for ddl in _DDL:
        sess.query(ddl)
    sess.query("INSERT INTO financials_std VALUES " + _fixture_rows())

    passes = compute.materialize(_Client(sess))
    assert passes > 30  # auto + executors + scores all ran

    def q(sql: str) -> str:
        return str(sess.query(sql, "CSV")).strip()

    # auto metric: net_margin = net_income/revenue*100 = 20 (percent, matches unit)
    assert float(q("SELECT value FROM metric_values WHERE metric='net_margin' "
                   "AND symbol='AAA' ORDER BY dt DESC LIMIT 1")) == 20.0
    # auto metric: gross_margin = (revenue-cost_of_revenue)/revenue*100 = 40
    assert float(q("SELECT value FROM metric_values WHERE metric='gross_margin' "
                   "AND symbol='AAA' ORDER BY dt DESC LIMIT 1")) == 40.0
    # window executor: roe = ttm(net_income)/avg(equity)*100 = 800/2000*100 = 40 (percent)
    assert float(q("SELECT round(value,1) FROM metric_values WHERE metric='roe' "
                   "AND symbol='AAA' ORDER BY dt DESC LIMIT 1")) == 40.0

    # many distinct metrics materialized
    assert int(q("SELECT count(DISTINCT metric) FROM metric_values")) > 20

    # cross-sectional score exists and ranks the stronger company higher
    paaa = float(q("SELECT value FROM metric_values WHERE metric='profitability_score' "
                   "AND symbol='AAA' ORDER BY dt DESC LIMIT 1"))
    pbbb = float(q("SELECT value FROM metric_values WHERE metric='profitability_score' "
                   "AND symbol='BBB' ORDER BY dt DESC LIMIT 1"))
    assert 0 <= pbbb < paaa <= 100
