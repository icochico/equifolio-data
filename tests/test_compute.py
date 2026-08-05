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
                cash_and_equivalents=500, shares_diluted=100, eps_diluted=2),
    "BBB": dict(revenue=1000, cost_of_revenue=800, gross_profit=200, operating_income=100,
                net_income=50, total_assets=8000, stockholders_equity=1500,
                operating_cash_flow=120, capex=70, interest_expense=30, pretax_income=70,
                income_tax_expense=20, debt_current=300, debt_noncurrent=2000,
                cash_and_equivalents=200, shares_diluted=50, eps_diluted=1),
}

_DDL = [
    "CREATE TABLE financials_std (symbol String, period_end Date, period_type String, "
    "field String, value Float64, filed Date) ENGINE=MergeTree ORDER BY (symbol, period_end, field, filed)",
    "CREATE TABLE eod_bars (symbol String, dt Date, close Float64, adj_close Float64, "
    "high Float64, low Float64, volume Float64) ENGINE=MergeTree ORDER BY (symbol, dt)",
    "CREATE TABLE metric_values (symbol String, metric String, dt Date, period_type String, "
    "value Float64) ENGINE=MergeTree ORDER BY (metric, symbol, dt)",
    "CREATE TABLE shares_outstanding (symbol String, period_end Date, basic Float64, "
    "diluted Float64, filed Date) ENGINE=MergeTree ORDER BY (symbol, period_end)",
    # ownership gold tables (executors read these; empty except the 13F fixture)
    "CREATE TABLE institutional_holdings (symbol String, holder_cik UInt64, period_end Date, "
    "shares Float64, value Float64, filed Date) ENGINE=MergeTree ORDER BY (symbol, period_end, holder_cik)",
    "CREATE TABLE insider_transactions (symbol String, insider_name String, insider_role String, "
    "txn_date Date, code String, shares Float64, price Float64, value Float64, filed Date) "
    "ENGINE=MergeTree ORDER BY (symbol, txn_date)",
    "CREATE TABLE activist_positions (symbol String, filer_name String, filing_type String, "
    "pct_of_class Float64, shares Float64, filed Date) ENGINE=MergeTree ORDER BY (symbol, filed)",
]


class _Client:
    def __init__(self, sess):
        self.sess = sess

    def command(self, sql):
        self.sess.query(sql)

    def query(self, sql):
        import types
        out = str(self.sess.query(sql, "TabSeparated")).strip()
        rows = [tuple(ln.split("\t")) for ln in out.splitlines()] if out else []
        return types.SimpleNamespace(result_rows=rows)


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
    # 13F fixture: H1 holds AAA in Q2 then exits (closed); H2 holds BBB in Q3.
    sess.query("INSERT INTO institutional_holdings VALUES "
               "('AAA',1,'2025-06-30',100,1000,'2025-08-01'),"
               "('BBB',2,'2025-09-30',200,2000,'2025-11-01')")
    # Form 4 fixture: recent insider buys (P) for two issuers.
    sess.query("INSERT INTO insider_transactions VALUES "
               "('AAA','X','CEO','2026-06-15','P',1000,10,10000,'2026-06-16'),"
               "('BBB','Y','CFO','2026-06-15','P',500,20,10000,'2026-06-16')")
    # 13D/G fixture: an activist 5.63% stake in AAA.
    sess.query("INSERT INTO activist_positions VALUES "
               "('AAA','ICAHN','13D',5.63,4036163,'2025-01-10')")
    # price bar after the last filing -> Tier-2 valuation grid (market_cap, pe, ...)
    sess.query("INSERT INTO eod_bars VALUES "
               "('AAA','2026-01-15',50,50,51,49,1000),('BBB','2026-01-15',30,30,31,29,1000)")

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

    # ownership (13F) metric materialized: H1 exited AAA in Q3 -> 1 closed position
    assert float(q("SELECT value FROM metric_values WHERE metric='institutional_closed_positions' "
                   "AND symbol='AAA' ORDER BY dt DESC LIMIT 1")) == 1.0
    # insider (Form 4) metrics are as-of snapshots -> materialized from the fixture
    assert int(q("SELECT count(*) FROM metric_values WHERE period_type='snapshot'")) > 0
    # 13D/G activist metric materialized: largest current stake in AAA = 5.63%
    assert float(q("SELECT value FROM metric_values WHERE metric='activist_ownership_pct' "
                   "AND symbol='AAA' ORDER BY dt DESC LIMIT 1")) == 5.63

    # Tier-2 valuation (price x latest-filed fundamentals): AAA @ close 50, 100 shares,
    # ttm_eps = 4 * 2 = 8  ->  market_cap = 5000, pe = 50/8 = 6.25
    assert float(q("SELECT value FROM metric_values WHERE metric='market_cap' "
                   "AND symbol='AAA'")) == 5000.0
    assert float(q("SELECT round(value,2) FROM metric_values WHERE metric='pe_ratio' "
                   "AND symbol='AAA'")) == 6.25
    # ev = market_cap + net_debt (100+900-500=500) = 5500
    assert float(q("SELECT value FROM metric_values WHERE metric='enterprise_value' "
                   "AND symbol='AAA'")) == 5500.0
    assert int(q("SELECT count(*) FROM metric_values WHERE metric='market_cap'")) == 2


def test_missing_fact_is_null_not_zero():
    """A fact the filer didn't report must be NULL, never 0.

    ClickHouse's anyIf returns the type default (0.0) when no row matches, which
    silently turned a MISSING fact into a ZERO fact: it broke coalesce chains
    (gross_profit ?? revenue - cost_of_revenue picked the phantom 0, so
    gross_margin came out 0% instead of ~55%) and reported unknowns as real values.
    """
    from chdb import session as chs

    sess = chs.Session()
    for ddl in _DDL:
        sess.query(ddl)
    # a filer reporting revenue + cost_of_revenue but NO gross_profit and NO
    # operating_cash_flow/capex (exactly SPCX's Q2-2026 shape)
    vals = []
    for q in QUARTERS:
        for field, v in (("revenue", 1000), ("cost_of_revenue", 400),
                         ("net_income", 100), ("total_assets", 5000),
                         ("stockholders_equity", 2000)):
            vals.append(f"('ZZZ','{q}','quarterly','{field}',{v},'{q}')")
    sess.query("INSERT INTO financials_std VALUES " + ",".join(vals))
    compute.materialize(_Client(sess))

    def q(sql: str) -> str:
        return str(sess.query(sql, "CSV")).strip()

    # gross_profit is absent -> the coalesce must fall through to revenue - cost
    assert float(q("SELECT round(value,1) FROM metric_values WHERE metric='gross_profit_calc' "
                   "AND symbol='ZZZ' ORDER BY dt DESC LIMIT 1")) == 600.0
    assert float(q("SELECT round(value,1) FROM metric_values WHERE metric='gross_margin' "
                   "AND symbol='ZZZ' ORDER BY dt DESC LIMIT 1")) == 60.0

    # operating_cash_flow/capex absent -> free_cash_flow must be ABSENT, not 0
    assert q("SELECT count() FROM metric_values WHERE metric='free_cash_flow' "
             "AND symbol='ZZZ'") == "0"


def test_batching_and_incremental_refresh():
    from chdb import session as chs

    sess = chs.Session()
    for ddl in _DDL:
        sess.query(ddl)
    sess.query("INSERT INTO financials_std VALUES " + _fixture_rows())
    c = _Client(sess)

    def nm(sym: str) -> float:
        return float(str(sess.query(
            f"SELECT round(value,2) FROM metric_values WHERE metric='net_margin' "
            f"AND symbol='{sym}' ORDER BY dt DESC LIMIT 1", "CSV")).strip())

    # one symbol per batch must give the same answer as a full pass
    compute.materialize(c, batch_size=1)
    assert nm("AAA") == 20.0 and nm("BBB") == 5.0

    # restate AAA's latest net income; refresh ONLY AAA (incremental)
    sess.query("INSERT INTO financials_std VALUES "
               "('AAA','2025-12-31','quarterly','net_income',400,'2026-02-01')")
    compute.materialize(c, symbols=["AAA"])
    assert nm("AAA") == 40.0    # 400/1000 -> updated
    assert nm("BBB") == 5.0     # untouched by the AAA-only refresh
