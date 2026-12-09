"""Compute layer end-to-end in ClickHouse (chdb): financials_std -> metric_values.

Loads two companies' quarterly fundamentals, runs materialize(), and checks that
auto metrics, window executors, and cross-sectional scores all land with correct
values. Skips where chdb isn't installed.
"""
from __future__ import annotations

import contextlib
import time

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
                shares_diluted=50, eps_diluted=1),   # no cash line: see the EV assertion
}

_DDL = [
    # The as-adjusted balances of new listings (042), read by the snapshot.
    "CREATE TABLE prospectus_financials (symbol String, source String, period_end Date, "
    "period_type String, field String, value Float64, ipo_date Date, as_of Date) "
    "ENGINE=ReplacingMergeTree(as_of) ORDER BY (symbol, field, period_type, period_end)",
    "CREATE TABLE financials_std (symbol String, period_end Date, period_type String, "
    "field String, value Float64, filed Date, first_filed Date DEFAULT filed, tag String DEFAULT '') "
    "ENGINE=MergeTree ORDER BY (symbol, period_end, field, filed)",
    "CREATE TABLE eod_bars (symbol String, dt Date, close Float64, adj_close Float64, "
    "high Float64, low Float64, volume Float64) ENGINE=ReplacingMergeTree ORDER BY (symbol, dt)",
    # The default price relation for metrics: 13F-derived quarter-end marks, the
    # only price data the platform may redistribute.
    "CREATE TABLE price_marks (symbol String, dt Date, close Float64, filers UInt32, "
    "spread Float64, source String) ENGINE=MergeTree ORDER BY (symbol, dt)",
    "CREATE TABLE metric_values (symbol String, metric String, dt Date, period_type String, "
    "value Float64, ingested_at DateTime DEFAULT now()) ENGINE=MergeTree ORDER BY (metric, symbol, period_type, dt)",
    "CREATE TABLE shares_outstanding (symbol String, period_end Date, basic Float64, "
    "diluted Float64, filed Date) ENGINE=MergeTree ORDER BY (symbol, period_end)",
    # ownership gold tables (executors read these; empty except the 13F fixture)
    "CREATE TABLE institutional_holdings (symbol String, holder_cik UInt64, period_end Date, "
    "shares Float64, value Float64, filed Date) ENGINE=ReplacingMergeTree ORDER BY (symbol, period_end, holder_cik)",
    "CREATE TABLE insider_transactions (symbol String, insider_name String, insider_role String, "
    "txn_date Date, code String, shares Float64, price Float64, value Float64, filed Date) "
    "ENGINE=ReplacingMergeTree ORDER BY (symbol, txn_date, insider_name, code, price, shares)",
    "CREATE TABLE activist_positions (symbol String, filer_name String, filing_type String, "
    "pct_of_class Float64, shares Float64, filed Date) "
    "ENGINE=ReplacingMergeTree ORDER BY (symbol, filed, filer_name)",
    "CREATE TABLE corporate_actions (symbol String, dt Date, kind String, amount Float64, "
    "ingested_at DateTime DEFAULT now()) ENGINE=ReplacingMergeTree(ingested_at) ORDER BY (symbol, dt, kind)",
    "CREATE TABLE adr_ratios (symbol String, ratio Float64, ingested_at DateTime DEFAULT now()) "
    "ENGINE=ReplacingMergeTree(ingested_at) ORDER BY symbol",
    "CREATE TABLE class_shares (symbol String, cik UInt64, class_name String, shares Float64, "
    "total_shares Float64, as_of Date, accession String, filed Date, ingested_at DateTime DEFAULT now()) "
    "ENGINE=ReplacingMergeTree(ingested_at) ORDER BY (symbol, as_of)",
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
    sess.query("INSERT INTO financials_std (symbol, period_end, period_type, field, value, filed) VALUES " + _fixture_rows())
    # 13F fixture: H1 holds AAA in Q2 then exits (closed); H3 holds AAA through
    # both quarters; H2 holds BBB in Q3.
    #
    # H3 is what makes the exit knowable. A closed position is an absence, and
    # an absence only means a sale in a quarter the symbol actually has settled
    # data for — without a second AAA quarter of its own, H1 not reporting in Q3
    # is indistinguishable from AAA having no Q3 coverage at all.
    #
    # Inserted twice, as a nightly reload of an already-loaded partition does:
    # the copies stay until the table merges, and must not double any sum.
    for _ in range(2):
        sess.query("INSERT INTO institutional_holdings VALUES "
                   "('AAA',1,'2025-06-30',100,1000,'2025-08-01'),"
                   "('AAA',3,'2025-06-30',50,500,'2025-08-01'),"
                   "('AAA',3,'2025-09-30',50,500,'2025-11-01'),"
                   "('BBB',2,'2025-09-30',200,2000,'2025-11-01')")
    # Form 4 fixture: recent insider buys (P) for two issuers.
    sess.query("INSERT INTO insider_transactions VALUES "
               "('AAA','X','CEO','2026-06-15','P',1000,10,10000,'2026-06-16'),"
               "('BBB','Y','CFO','2026-06-15','P',500,20,10000,'2026-06-16')")
    # 13D/G fixture: an activist 5.63% stake in AAA.
    sess.query("INSERT INTO activist_positions VALUES "
               "('AAA','ICAHN','13D',5.63,4036163,'2025-01-10')")
    # price after the last filing -> Tier-2 valuation grid (market_cap, pe, ...)
    sess.query("INSERT INTO eod_bars VALUES "
               "('AAA','2026-01-15',50,50,51,49,1000),('BBB','2026-01-15',30,30,31,29,1000)")
    sess.query("INSERT INTO price_marks VALUES "
               "('AAA','2026-01-15',50,120,0.0,'sec_13f'),"
               "('BBB','2026-01-15',30,120,0.0,'sec_13f')")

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

    # ownership (13F) metric materialized: H1 exited AAA in Q3 -> 1 closed
    # position. H3, which reports in both quarters, is not counted.
    assert float(q("SELECT value FROM metric_values WHERE metric='institutional_closed_positions' "
                   "AND symbol='AAA' ORDER BY dt DESC LIMIT 1")) == 1.0
    # BBB's own grid has one quarter and must not borrow AAA's: a holder whose
    # last report is the newest quarter that symbol has may not be called a
    # seller. Numbering quarters across all symbols at once did exactly that.
    assert q("SELECT value FROM metric_values WHERE metric='institutional_closed_positions' "
             "AND symbol='BBB'") == ''
    # Net flow is read among filers reporting both quarters: H1 files nothing
    # for Q3, so its 100 AAA shares are no sale, and H3 held 50 throughout.
    # BBB has one quarter on file, so no flow (not its whole holding, bought).
    assert float(q("SELECT value FROM metric_values WHERE metric='institutional_net_flow' "
                   "AND symbol='AAA' ORDER BY dt DESC LIMIT 1")) == 0.0
    assert q("SELECT value FROM metric_values WHERE metric='institutional_net_flow' AND symbol='BBB'") == ''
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
    # BBB files debt but no cash line: its debt still counts. A NULL net debt
    # sent EV to the debt-free rule, market cap less cash, which dropped it.
    mc_bbb = float(q("SELECT value FROM metric_values WHERE metric='market_cap' AND symbol='BBB'"))
    assert float(q("SELECT value FROM metric_values WHERE metric='enterprise_value' "
                   "AND symbol='BBB'")) == mc_bbb + 2300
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
    sess.query("INSERT INTO financials_std (symbol, period_end, period_type, field, value, filed) VALUES " + ",".join(vals))
    compute.materialize(_Client(sess))

    def q(sql: str) -> str:
        return str(sess.query(sql, "CSV")).strip()

    # gross_profit is absent -> the coalesce must fall through to revenue - cost
    assert float(q("SELECT round(value,1) FROM metric_values WHERE metric='gross_profit_calc' "
                   "AND symbol='ZZZ' AND period_type='quarterly' ORDER BY dt DESC LIMIT 1")) == 600.0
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
    sess.query("INSERT INTO financials_std (symbol, period_end, period_type, field, value, filed) VALUES " + _fixture_rows())
    c = _Client(sess)

    def nm(sym: str) -> float:
        return float(str(sess.query(
            f"SELECT round(value,2) FROM metric_values WHERE metric='net_margin' "
            f"AND symbol='{sym}' AND period_type='quarterly' ORDER BY dt DESC LIMIT 1", "CSV")).strip())

    # one symbol per batch must give the same answer as a full pass
    compute.materialize(c, batch_size=1)
    assert nm("AAA") == 20.0 and nm("BBB") == 5.0

    # restate AAA's latest net income; refresh ONLY AAA (incremental)
    sess.query("INSERT INTO financials_std (symbol, period_end, period_type, field, value, filed) VALUES "
               "('AAA','2025-12-31','quarterly','net_income',400,'2026-02-01')")
    compute.materialize(c, symbols=["AAA"])
    assert nm("AAA") == 40.0    # 400/1000 -> updated
    assert nm("BBB") == 5.0     # untouched by the AAA-only refresh


# --- scoped recompute must not redefine the scores view --------------------

class _RecordingClient:
    """Captures commands; every query returns nothing."""

    def __init__(self):
        self.commands: list[str] = []

    def command(self, sql, *a, **kw):
        self.commands.append(sql)

    def query(self, sql, *a, **kw):
        class _R:
            result_rows: list = []
        return _R()


def test_a_metric_scoped_run_leaves_the_scores_view_alone():
    """`metrics=[...]` refreshes those ids only. Rebuilding scores_wide from that
    subset would narrow the view; with no scores in the subset it emits
    `WHERE metric IN ()` and replaces a working view with a broken one."""
    from src.load import compute

    client = _RecordingClient()
    compute.materialize(client, metrics=["institutional_ownership_pct"])

    views = [c for c in client.commands if "scores_wide" in c]
    assert views == [], "a scoped run must not redefine the view"
    assert not any("IN ()" in c for c in client.commands)


def test_a_full_run_still_rebuilds_the_scores_view():
    from src.load import compute

    client = _RecordingClient()
    compute.materialize(client)

    views = [c for c in client.commands if "CREATE OR REPLACE VIEW scores_wide" in c]
    assert len(views) == 1
    assert "IN ()" not in views[0]


def test_a_ttm_figure_requires_four_real_quarters():
    """`ROWS BETWEEN 3 PRECEDING` does not require four rows, and `sum()` skips
    NULLs, so a single positive quarter could be published as a full year's EPS.
    365 of 2,097 symbols carried a positive P/E against negative trailing income
    — Core Scientific at 39x on a $2.58B loss.
    """
    from src.load import compute

    sql = compute._quarterly_snapshot_sql()
    for name in list(compute._SNAP_TTM) + ["ttm_eps"]:
        assert f"AS {name}" in sql
    # count() ignores NULLs, which is what makes the guard mean "four quarters
    # that actually reported this field" rather than "four rows". One per TTM
    # column, plus ttm_eps, which is built from net income.
    assert sql.count("count(") == len(compute._SNAP_TTM) + 1
    assert "ROWS BETWEEN 3 PRECEDING AND CURRENT ROW" in sql, "the frame itself is right"


def test_every_ttm_column_is_guarded_not_just_eps():
    """The bug was in the window, not in one metric, so revenue, EBITDA, EBIT,
    FCF and dividends were all exposed to the same partial-year arithmetic."""
    from src.load import compute

    sql = compute._quarterly_snapshot_sql()
    for name, expr in compute._SNAP_TTM.items():
        assert f"if(count({expr}) OVER w4 = 4 AND " in sql, name
        assert f"sum({expr}) OVER w4, NULL) AS {name}" in sql, name


def test_ttm_requires_four_consecutive_quarters_not_four_rows():
    """Where a fourth quarter was never filed, the last four ROWS span fifteen
    months: the sum omits one quarter and includes one from the year before.
    Every TTM column must refuse a frame wider than three quarters back."""
    from src.load import compute

    sql = compute._quarterly_snapshot_sql()
    guard = "dateDiff('day', min(period_end) OVER w4, period_end) <= 300"
    assert sql.count(guard) == len(compute._SNAP_TTM) + 1


def test_ttm_eps_is_net_income_over_current_shares_not_summed_per_share():
    """Reported per-share figures are not on one basis across a split —
    ServiceNow's quarters read 0.37, 2.40, 0.45 with the 2.40 on pre-split
    shares — so TTM EPS divides trailing net income by the current count."""
    from src.load import compute

    sql = compute._quarterly_snapshot_sql()
    assert f"sum(net_income) OVER w4 / {compute._SHARES}" in sql
    assert "sum(eps_diluted)" not in sql
    assert "net_income" in compute._SNAP_Q_FIELDS


def test_a_pre_revenue_company_is_not_excluded_from_metrics():
    """Requiring a revenue line discarded companies that have none yet.

    The `HAVING revenue IS NOT NULL` guard was there to drop phantom quarters
    built from dei cover-page dates; those are now removed in normalize.py, so
    the test only excluded pre-revenue filers. Oklo reports a $48.5m quarterly
    loss, total assets and equity every quarter and had 21 of its 23 quarters
    thrown away — 131,846 periods across 7,440 symbols platform-wide, with
    2,162 symbols getting no metrics at all.
    """
    from src.load import compute

    wide = compute._facts_wide_sql(compute_registry())
    # Revenue may be one way to qualify; it must not be the ONLY way, or a
    # company that has not started selling is erased.
    assert "net_income IS NOT NULL" in wide, "a loss-making filer must qualify"
    assert "operating_income IS NOT NULL" in wide
    assert "total_assets IS NOT NULL" not in wide, (
        "a balance sheet alone cannot feed income-derived metrics, and admitting "
        "those periods grew the working set 35% on a memory-bound box"
    )

    # The snapshot projects a narrower column set, so its guard must only name
    # columns that query actually selects.
    snap = compute._fundamentals_snapshot_sql()
    assert "operating_income IS NOT NULL" in snap, (
        "the snapshot needs its own non-revenue route to qualifying"
    )
    assert "net_income IS NOT NULL" not in snap, (
        "the snapshot does not project net_income; naming it is an error"
    )


def compute_registry():
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "metrics", "engine"))
    import registry as R
    return R.load()


def test_the_destination_is_merged_during_a_full_rebuild():
    """Parts accumulate across batches and the score phase reads all of them.

    A full universe run left 5,294 active parts in `metric_values`; the
    percentile scores then hold one stream per part and the run fails from the
    middle onward. It looks like a batch-size problem and is not — shrinking
    batches produced 4,038 failures against 363 at the larger size, because
    more batches mean more parts.
    """
    import inspect
    from src.load import compute

    src = inspect.getsource(compute._materialize)
    assert "_merge_destination(client, dest)" in src, "the run must merge as it goes"
    assert "_MERGE_EVERY_N_BATCHES" in src

    # And a merge failure must not abort the rebuild.
    merge_src = inspect.getsource(compute._merge_destination)
    assert "except Exception" in merge_src


def test_annual_only_filers_get_a_snapshot_from_their_filed_years():
    """A 20-F filer has no quarters; its filed year IS a trailing twelve months.
    Without this, Shell, Cameco and RELX had full statements and no valuation."""
    from src.load import compute
    sql = compute._annual_year_sql("SELECT 1")
    assert "period_type = 'annual'" in sql
    assert "(revenue) AS ttm_revenue" in sql, "the filed year is used as-is, not summed"
    assert f"net_income / {compute._SHARES}" in sql
    assert "OVER w4" not in sql, "no window: nothing filed for the year is summed"
    assert "min(first_filed)" in sql, "visibility keys on the original filing date"
    # Only 6-K released quarters are summed, and only into revenue.
    assert "startsWith(tag, '6-K:')" in compute._released_ttm_revenue_sql()


def test_paths_are_disjoint_and_routed_by_whether_quarters_yield_a_ttm():
    """Eligibility is 'quarters yield no TTM', not 'files no quarters' — Shell
    files interims but a 20-F has no Q4 — and a filer leaves the quarterly path
    only when the annual path takes it, or recent listings lose their market cap."""
    from src.load import compute
    sql = compute._fundamentals_snapshot_sql()
    assert "UNION ALL" in sql
    assert "WHERE (ttm_revenue IS NOT NULL OR ttm_eps IS NOT NULL)" in sql
    assert "OR symbol NOT IN (" in sql, "non-rerouted filers must stay on the quarterly path"


def test_share_count_falls_back_to_the_cover_when_diluted_is_in_thousands():
    """Bitdeer tagged 234,319 diluted shares against 235,552,084 on its cover;
    a normal gap between the two (options, weighted average) is kept as filed."""
    import chdb.session as chs

    from src.load import compute

    sess = chs.Session()
    q = lambda sql: sess.query(sql, "CSV").bytes().decode().strip()
    rows = {"thousands": ("234319", "235552084"), "normal": ("104", "100"),
            "no cover": ("50", "NULL"), "no diluted": ("NULL", "70")}
    got = {k: q(f"SELECT {compute._SHARES} FROM (SELECT CAST({d}, 'Nullable(Float64)') "
                f"shares_diluted, CAST({c}, 'Nullable(Float64)') cover_shares)")
           for k, (d, c) in rows.items()}
    assert got == {"thousands": "235552084", "normal": "104", "no cover": "50",
                   "no diluted": "70"}


def test_total_debt_takes_the_larger_of_lines_and_footnote():
    """Balance-sheet debt tagged with extension elements leaves only the
    footnote total (CoreWeave); a filer tagging both keeps the larger."""
    import chdb.session as chs

    sess = chs.Session()
    q = lambda sql: sess.query(sql, "CSV").bytes().decode().strip()
    f = ("coalesce(greatest(coalesce(c + n, c, n), t), coalesce(c + n, c, n), t)")
    rows = {"footnote only": ("NULL", "NULL", "35551"), "lines only": ("6", "20", "NULL"),
            "both": ("6", "20", "25"), "none": ("NULL", "NULL", "NULL")}
    got = {k: q(f"SELECT {f} FROM (SELECT CAST({c}, 'Nullable(Float64)') c, "
                f"CAST({n}, 'Nullable(Float64)') n, CAST({t}, 'Nullable(Float64)') t)")
           for k, (c, n, t) in rows.items()}
    assert got == {"footnote only": "35551", "lines only": "26", "both": "26", "none": "\\N"}


def test_debt_to_equity_is_not_taken_of_a_half_mapped_sheet():
    """The engine's rule matches fin_ratios and the API: a current-debt line
    with no non-current one and no footnote total is a half-mapped sheet
    (JPMorgan's $72bn current against ~$400bn of unmapped long-term debt read
    0.19x), and no debt line at all beside a filed equity is unknown. Both are
    stored as not meaningful (NaN, served as null), so a reader does not fall
    back to an older period's ratio as current. Lines filed at 0 are no debt."""
    import chdb.session as chs

    sess = chs.Session()
    expr = compute.C.inline("debt_to_equity", compute.R.load())
    q = lambda sql: sess.query(sql, "CSV").bytes().decode().strip()
    rows = {"half-mapped": ("72.43", "NULL", "NULL", "374.6"),
            "half-mapped + total": ("50", "NULL", "200", "400"),
            "long-term only": ("NULL", "300", "NULL", "600"),
            "both lines": ("100", "300", "NULL", "800"),
            "zero lines": ("0", "0", "NULL", "500"),
            "no line": ("NULL", "NULL", "NULL", "500"),
            "no balance sheet": ("NULL", "NULL", "NULL", "NULL"),
            # Anthropic's 30 September, before its IPO: $130.5bn of notes over
            # -$149.9bn of equity read -0.87x, the least levered in the
            # universe to a percentile. Its edge_cases say not meaningful.
            "negative equity": ("NULL", "130.502", "NULL", "-149.873"),
            "zero equity": ("NULL", "100", "NULL", "0")}
    got = {k: q(f"SELECT {expr} FROM (SELECT CAST({c}, 'Nullable(Float64)') debt_current, "
                f"CAST({n}, 'Nullable(Float64)') debt_noncurrent, "
                f"CAST({t}, 'Nullable(Float64)') debt_total, "
                f"CAST({e}, 'Nullable(Float64)') stockholders_equity) AS f")
           for k, (c, n, t, e) in rows.items()}
    assert got == {"half-mapped": "nan", "half-mapped + total": "0.5", "long-term only": "0.5",
                   "both lines": "0.5", "zero lines": "0", "no line": "nan",
                   "no balance sheet": "\\N", "negative equity": "nan", "zero equity": "nan"}


class _ClockClient(_RecordingClient):
    """Records commands; `SELECT toString(now())` answers with a fixed time."""

    def query(self, sql, *a, **kw):
        class _R:
            result_rows = [("2026-10-14 00:45:00",)] if "now()" in sql else []
        return _R()


def test_a_metric_scoped_run_inserts_before_it_deletes():
    """Deleting first left the ownership metrics absent for the run's ~25 s,
    every five minutes, and a page read in the gap cached it."""
    from src.load import compute

    client = _ClockClient()
    compute.materialize(client, metrics=["institutional_ownership_pct"])
    deletes = [i for i, c in enumerate(client.commands) if "DELETE" in c]
    inserts = [i for i, c in enumerate(client.commands) if c.startswith("INSERT")]
    assert inserts and deletes and min(deletes) > max(inserts)
    assert "ingested_at < toDateTime('2026-10-14 00:45:00')" in client.commands[deletes[-1]]


def test_no_f_score_from_quarters_that_carry_none_of_its_inputs():
    """Nebius's 6-K quarters carry revenue alone: four rows made a 'full' year,
    every signal on a missing figure counted as a fail, and it scored 0/9
    while its filed 2025 passes at least five. A score needs four quarters of
    net income and operating cash flow and the period's total assets."""
    from chdb import session as chs

    sess = chs.Session()
    for ddl in _DDL:
        sess.query(ddl)
    qs = ["2024-03-31", "2024-06-30", "2024-09-30", "2024-12-31",
          "2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31"]
    vals = []
    for i, q in enumerate(qs):
        # Nebius's shape: 2024's 6-Ks carry net income, 2025's revenue, and
        # each year end its 20-F's total assets.
        if i < 4:
            vals.append(f"('REV','{q}','quarterly','net_income',-100,'{q}')")
        else:
            vals += [f"('REV','{q}','quarterly','revenue',{100 + 10 * i},'{q}')",
                     f"('REV','{q}','quarterly','cost_of_revenue',{30 + i},'{q}')"]
        if q.endswith("12-31"):
            vals.append(f"('REV','{q}','quarterly','total_assets',1000,'{q}')")
        for field, v in (("revenue", 100 + 10 * i), ("cost_of_revenue", 30), ("net_income", 10 + i),
                         ("operating_cash_flow", 15 + i), ("total_assets", 1000), ("current_assets", 300),
                         ("current_liabilities", 200), ("debt_noncurrent", 100), ("shares_diluted", 50)):
            vals.append(f"('FULL','{q}','quarterly','{field}',{v},'{q}')")
    sess.query("INSERT INTO financials_std (symbol, period_end, period_type, field, value, filed) VALUES "
               + ",".join(vals))
    compute.materialize(_Client(sess))
    out = str(sess.query("SELECT symbol, value FROM metric_values WHERE metric = 'piotroski_f_score' "
                         "AND dt = '2025-12-31'", "CSV")).strip()
    sess.close()
    got = dict(line.replace('"', "").split(",") for line in out.splitlines())
    assert "REV" not in got, got
    assert "FULL" in got, got


def test_interest_coverage_is_operating_income_over_interest():
    """Nebius's 2025: operating income -$611.7M, pretax +$13.8M on non-operating
    gains, interest $61.5M. Struck on pretax plus interest its coverage read
    1.22x where the Financial Health rating, on operating income, read -9.9x.
    Coverage is operating income first; pretax plus interest only for a filer
    that tags no operating income."""
    from chdb import session as chs

    sess = chs.Session()
    for ddl in _DDL:
        sess.query(ddl)
    vals = []
    for q in ("2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31"):
        for sym, field, v in (("OPS", "operating_income", -150), ("OPS", "pretax_income", 3.45),
                              ("OPS", "interest_expense", 15.375), ("OPS", "revenue", 130),
                              ("NOOI", "pretax_income", 20), ("NOOI", "interest_expense", 5), ("NOOI", "revenue", 100)):
            vals.append(f"('{sym}','{q}','quarterly','{field}',{v},'{q}')")
    sess.query("INSERT INTO financials_std (symbol, period_end, period_type, field, value, filed) VALUES "
               + ",".join(vals))
    compute.materialize(_Client(sess))
    out = str(sess.query("SELECT symbol, round(value, 2) FROM metric_values WHERE metric = 'interest_coverage' "
                         "AND dt = '2025-12-31' AND period_type = 'ttm'", "CSV")).strip()
    sess.close()
    got = dict(line.replace('"', "").split(",") for line in out.splitlines())
    assert got == {"OPS": "-9.76", "NOOI": "5"}, got


def test_a_metric_the_registry_declares_ttm_is_trailing_twelve_months():
    """free_cash_flow, fcf_margin and the margins are declared TTM, but the
    engine evaluated each quarter alone: CRDO's free cash flow read $82.9M, its
    latest quarter, against a filed trailing year of $438.6M. At each quarter
    end such a metric is the four consecutive quarters ending there; a ratio is
    built from those sums, not averaged; the year's own row is unchanged."""
    from chdb import session as chs

    sess = chs.Session()
    for ddl in _DDL:
        sess.query(ddl)
    ocf = {"2025-03-31": 100, "2025-06-30": 200, "2025-09-30": 300, "2025-12-31": 400, "2026-03-31": 500}
    vals = []
    for q, o in ocf.items():
        for field, v in (("revenue", 1000 + o), ("operating_cash_flow", o), ("capex", 50),
                         ("net_income", 100), ("total_assets", 5000), ("stockholders_equity", 2000)):
            vals.append(f"('TTM','{q}','quarterly','{field}',{v},'{q}')")
    for field, v in (("revenue", 5000), ("operating_cash_flow", 1000), ("capex", 200), ("net_income", 400)):
        vals.append(f"('TTM','2025-12-31','annual','{field}',{v},'2025-12-31')")
    sess.query("INSERT INTO financials_std (symbol, period_end, period_type, field, value, filed) VALUES "
               + ",".join(vals))
    compute.materialize(_Client(sess))

    def q(sql: str) -> str:
        return str(sess.query(sql, "CSV")).strip()

    fcf = lambda d, pt: q(f"SELECT round(value,2) FROM metric_values WHERE metric='free_cash_flow' "  # noqa: E731
                          f"AND symbol='TTM' AND dt='{d}' AND period_type='{pt}'")
    # 2026-03-31: (200+300+400+500) - 4*50 = 1200; the quarter itself stays 450.
    assert float(fcf("2026-03-31", "ttm")) == 1200.0
    assert float(fcf("2026-03-31", "quarterly")) == 450.0
    # Three quarters are no trailing year: no row, rather than a part-year sum.
    assert fcf("2025-09-30", "ttm") == ""
    # The annual row is the year's own filing.
    assert float(fcf("2025-12-31", "annual")) == 800.0
    # A ratio of sums: 1200 / (4*1000 + 1400) = 22.22%.
    assert float(q("SELECT round(value,2) FROM metric_values WHERE metric='fcf_margin' AND symbol='TTM' "
                   "AND dt='2026-03-31' AND period_type='ttm'")) == 22.22
    sess.close()



def test_a_filer_whose_quarters_come_only_from_6k_releases_keeps_its_annual_snapshot():
    """6-K releases prove a foreign filer's quarterly revenue, but its balance
    sheet and share count stay in the 20-F: on the quarterly path its market
    value, P/E and net debt would all be NULL. It keeps the annual path."""
    from chdb import session as chs

    sess = chs.Session()
    for ddl in _DDL:
        sess.query(ddl)
    vals = []
    for field, v in (("revenue", 5000), ("net_income", 400), ("stockholders_equity", 9000),
                     ("shares_diluted", 100), ("total_assets", 20000)):
        vals.append(f"('FPI','2025-12-31','annual','{field}',{v},'2026-03-01','2026-03-01','us-gaap')")
    for q in ("2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30"):
        vals.append(f"('FPI','{q}','quarterly','revenue',1500,'2026-08-01','2026-08-01','6-K:0001-26-1')")
    sess.query("INSERT INTO financials_std VALUES " + ",".join(vals))
    out = str(sess.query(f"SELECT stockholders_equity, shares_outstanding FROM ({compute._fundamentals_snapshot_sql()}) "
                         "WHERE symbol = 'FPI' ORDER BY filed DESC LIMIT 1", "CSV")).strip()
    sess.close()
    assert out.split(",") == ["9000", "100"], out


def test_a_6k_filers_trailing_revenue_is_its_released_quarters_on_its_20f_balance_sheet():
    """Nebius's P/S and EV/Revenue were struck on its fiscal year ($530M) while
    its 6-Ks had already put the trailing four quarters at $1.36B. Each release
    of a fourth consecutive quarter is a snapshot from its own date, carrying the
    latest 20-F's balance sheet and share count; a 20-F filed after a newer
    trailing year takes that trailing revenue rather than its own year's."""
    from chdb import session as chs

    sess = chs.Session()
    for ddl in _DDL:
        sess.query(ddl)
    vals = []
    for field, v in (("revenue", 4600), ("net_income", 400), ("stockholders_equity", 9000),
                     ("shares_diluted", 100), ("total_assets", 20000)):
        vals.append(f"('FPI','2025-12-31','annual','{field}',{v},'2026-04-30','2026-04-30','us-gaap')")
    for q, rev, filed in (("2025-03-31", 1000, "2025-05-13"), ("2025-06-30", 1100, "2025-08-12"),
                          ("2025-09-30", 1200, "2025-11-12"), ("2025-12-31", 1300, "2026-02-12"),
                          ("2026-03-31", 1500, "2026-05-13"), ("2026-06-30", 2000, "2026-08-12")):
        vals.append(f"('FPI','{q}','quarterly','revenue',{rev},'{filed}','{filed}','6-K:0001-{filed}')")
    sess.query("INSERT INTO financials_std VALUES " + ",".join(vals))
    rows = str(sess.query(
        f"SELECT filed, ttm_revenue, stockholders_equity, shares_outstanding "
        f"FROM ({compute._fundamentals_snapshot_sql()}) WHERE symbol = 'FPI' ORDER BY filed", "CSV")).strip()
    sess.close()
    got = [r.replace('"', "").split(",") for r in rows.splitlines()]
    # The 20-F's own date: the trailing year to December, which is its fiscal year.
    # Then each release: 1100+1200+1300+1500 and 1200+1300+1500+2000.
    assert got == [["2026-04-30", "4600", "9000", "100"],
                   ["2026-05-13", "5100", "9000", "100"],
                   ["2026-08-12", "6000", "9000", "100"]], rows


def test_an_annual_filer_without_released_quarters_keeps_its_years_revenue():
    from chdb import session as chs

    sess = chs.Session()
    for ddl in _DDL:
        sess.query(ddl)
    vals = [f"('FPA','2025-12-31','annual','{f}',{v},'2026-03-01','2026-03-01','us-gaap')"
            for f, v in (("revenue", 5000), ("stockholders_equity", 9000), ("shares_diluted", 100))]
    sess.query("INSERT INTO financials_std VALUES " + ",".join(vals))
    out = str(sess.query(f"SELECT ttm_revenue FROM ({compute._fundamentals_snapshot_sql()}) "
                         "WHERE symbol = 'FPA'", "CSV")).strip()
    sess.close()
    assert out == "5000", out


def test_revenue_growth_needs_two_full_trailing_years_of_revenue():
    """Quarters with other fields but no revenue counted toward the trailing
    year: Nebius, with 2024 quarters carrying only net income from its 6-Ks,
    read 768% revenue growth. Each trailing year needs four reported,
    consecutive quarters of revenue itself, a year apart."""
    from chdb import session as chs

    sess = chs.Session()
    for ddl in _DDL:
        sess.query(ddl)
    vals = []
    qs = ["2024-09-30", "2024-12-31", "2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30"]
    for i, q in enumerate(qs):
        vals.append(f"('GAP','{q}','quarterly','net_income',10,'{q}','{q}','')")
        if i >= 2:  # revenue only from 2025 Q1
            vals.append(f"('GAP','{q}','quarterly','revenue',{100 * (i + 1)},'{q}','{q}','')")
        vals.append(f"('FULL','{q}','quarterly','revenue',{100 + 10 * i},'{q}','{q}','')")
    sess.query("INSERT INTO financials_std VALUES " + ",".join(vals))
    compute.materialize(_Client(sess))

    def g(sym):
        return str(sess.query(f"SELECT round(value,2) FROM metric_values WHERE metric='revenue_growth_yoy' "
                              f"AND symbol='{sym}' AND dt='2026-06-30'", "CSV")).strip()
    gap, full = g("GAP"), g("FULL")
    sess.close()
    assert gap == "", f"a partial prior year gave {gap}%"
    # (140+150+160+170) / (100+110+120+130) - 1 = 34.78%
    assert full == "34.78", full


def test_per_share_growth_is_measured_on_one_share_basis():
    """A CAGR across a split compared two share bases: Alphabet's 2019 EPS was
    filed as $49.16, before its 20-for-1, and its eps_cagr_3y for 2020-2022
    read -45% to -55%. Per-share growth reads EPS and share counts on today's
    basis — a split after the filing that supplied the figure is applied, as
    the statements endpoint does. Valuation keeps the as-filed figures, which
    pair with the price as it traded."""
    from chdb import session as chs

    sess = chs.Session()
    for ddl in _DDL:
        sess.query(ddl)
    sess.query("INSERT INTO corporate_actions (symbol, dt, kind, amount) VALUES "
               "('SPL','2022-07-15','split',10)")
    rows = []
    # 2020 and 2021 filed before the split, 2022 and 2023 after it.
    for year, eps, shares, filed in ((2020, 10.0, 100, "2021-02-01"), (2021, 11.0, 100, "2022-02-01"),
                                     (2022, 1.15, 1000, "2023-02-01"), (2023, 1.2, 1000, "2024-02-01")):
        for field, v in (("revenue", 1000), ("net_income", eps * shares),
                         ("eps_diluted", eps), ("shares_diluted", shares)):
            rows.append(f"('SPL','{year}-12-31','annual','{field}',{v},'{filed}')")
    sess.query("INSERT INTO financials_std (symbol, period_end, period_type, field, value, filed) "
               "VALUES " + ",".join(rows))
    compute.materialize(_Client(sess))
    got = float(str(sess.query(
        "SELECT round(value, 2) FROM metric_values WHERE metric='eps_cagr_3y' AND symbol='SPL' "
        "AND dt='2023-12-31'", "CSV")).strip())
    assert got == 6.27  # (1.2 / 1.0)^(1/3) - 1, not (1.2 / 10.0)^(1/3) - 1 = -50.7%


#: The day's guarded close (transform/market_snapshot.py), only the columns the
#: price relation reads.
_SNAPSHOT_DDL = ("CREATE TABLE market_snapshot (symbol String, as_of Date, price Nullable(Float64), "
                 "price_date Nullable(Date), price_source String, split_factor Float64) "
                 "ENGINE=ReplacingMergeTree ORDER BY (symbol, as_of)")


@contextlib.contextmanager
def _valuation_session(snapshot_rows: str | None):
    from chdb import session as chs

    sess = chs.Session()
    for ddl in _DDL:
        sess.query(ddl)
    if snapshot_rows is not None:
        sess.query(_SNAPSHOT_DDL)
        if snapshot_rows:
            sess.query("INSERT INTO market_snapshot VALUES " + snapshot_rows)
    sess.query("INSERT INTO financials_std (symbol, period_end, period_type, field, value, filed) VALUES "
               + _fixture_rows())
    sess.query("INSERT INTO price_marks VALUES ('AAA','2026-01-15',50,120,0.0,'sec_13f'),"
               "('BBB','2026-01-15',30,120,0.0,'sec_13f')")
    try:
        yield sess
    finally:
        sess.close()


def _market_caps(sess, symbol):
    out = str(sess.query("SELECT dt, value FROM metric_values WHERE metric='market_cap' "
                         f"AND symbol='{symbol}' ORDER BY dt", "TabSeparated")).strip()
    return [(d, float(v)) for d, v in (ln.split("\t") for ln in out.splitlines())] if out else []


def test_market_value_is_struck_on_the_latest_iex_close():
    # AAA's IEX close of 60 on 20 January follows its 13F mark of 50: the mark
    # history stays, and the newest market value is 100 shares x 60.
    with _valuation_session(
        "('AAA','2026-01-21',60,'2026-01-20','iex',1.0),"
        # BBB moved by a split ratio after its count was filed: the snapshot
        # withholds it, and so must the metrics.
        "('BBB','2026-01-21',3,'2026-01-20','iex',10.0)") as sess:
        compute.materialize(_Client(sess))
        assert _market_caps(sess, "AAA") == [("2026-01-15", 5000.0), ("2026-01-20", 6000.0)]
        assert _market_caps(sess, "BBB") == [("2026-01-15", 1500.0)]


def test_only_an_iex_close_newer_than_the_mark_is_added():
    with _valuation_session(
        # An FTD or 13F close is already among the marks; an IEX close on the
        # mark's own day would duplicate its key.
        "('AAA','2026-01-21',61,'2026-01-20','ftd',1.0),"
        "('BBB','2026-01-16',31,'2026-01-15','iex',1.0)") as sess:
        compute.materialize(_Client(sess))
        assert _market_caps(sess, "AAA") == [("2026-01-15", 5000.0)]
        assert _market_caps(sess, "BBB") == [("2026-01-15", 1500.0)]


def test_the_newest_snapshot_is_read_and_older_closes_drop_out():
    with _valuation_session("('AAA','2026-01-21',60,'2026-01-20','iex',1.0)") as sess:
        compute.materialize(_Client(sess))
        time.sleep(1)  # the refresh deletes rows written before the second it starts
        sess.query("INSERT INTO market_snapshot VALUES ('AAA','2026-01-22',70,'2026-01-21','iex',1.0)")
        # The refresh after the day's snapshot: valuation only, in place.
        compute.materialize(_Client(sess), metrics=compute.valuation_metrics())
        assert _market_caps(sess, "AAA") == [("2026-01-15", 5000.0), ("2026-01-21", 7000.0)]


def test_without_a_snapshot_table_the_marks_alone_are_read():
    with _valuation_session(None) as sess:
        compute.materialize(_Client(sess))
        assert _market_caps(sess, "AAA") == [("2026-01-15", 5000.0)]


def test_a_metric_whose_refresh_failed_keeps_its_rows(monkeypatch):
    # The in-place refresh deletes what it superseded. A metric whose insert
    # failed superseded nothing: deleting its rows left every company without
    # a market cap until the next morning's rebuild.
    with _valuation_session("('AAA','2026-01-21',60,'2026-01-20','iex',1.0)") as sess:
        compute.materialize(_Client(sess))
        time.sleep(1)
        real_select, real_insert = compute._metric_select, compute._insert_metric
        monkeypatch.setattr(compute, "_metric_select", lambda m, *a, **k:
                            "SELECT broken" if m == "market_cap" else real_select(m, *a, **k))
        monkeypatch.setattr(compute, "_insert_metric", lambda m, *a, **k:
                            "INSERT INTO metric_values SELECT broken" if m == "market_cap"
                            else real_insert(m, *a, **k))
        n = compute.materialize(_Client(sess), metrics=["market_cap", "pe_ratio"])
        assert n == 1
        assert _market_caps(sess, "AAA") == [("2026-01-15", 5000.0), ("2026-01-20", 6000.0)]


def test_daily_price_metrics_are_not_computed_from_quarterly_marks():
    # Windows over marks count quarters, not trading days: Marvell's 30-day
    # volatility read 237%, its RSI 100 and its six-month return 342% against
    # +167%. The family is computed from daily bars into price_analytics only.
    with _valuation_session(None) as sess:
        sess.query("INSERT INTO price_marks VALUES "
                   + ",".join(f"('AAA','{d}',{p},120,0.0,'sec_13f')" for d, p in
                              (("2025-03-31", 20), ("2025-06-30", 30), ("2025-09-30", 40),
                               ("2025-12-31", 45))))
        compute.materialize(_Client(sess))
        ids = ", ".join(f"'{m}'" for m in compute.daily_price_metrics())
        leaked = str(sess.query(f"SELECT DISTINCT metric FROM metric_values WHERE metric IN ({ids})",
                                "CSV")).split()
        assert leaked == []
        assert _market_caps(sess, "AAA")  # the valuation family still is


def test_rows_of_the_daily_price_family_left_from_marks_are_removed():
    # Rows written before the family moved to price_analytics stayed readable:
    # a metric-scoped refresh never touches them, and a symbol-scoped build
    # copied them forward.
    with _valuation_session(None) as sess:
        sess.query("INSERT INTO metric_values (symbol, metric, dt, period_type, value) VALUES "
                   "('AAA','rsi_14','2025-09-30','daily',100.0),"
                   "('AAA','volatility_30d','2025-09-30','daily',236.8)")
        compute.materialize(_Client(sess), metrics=["market_cap"])
        left = str(sess.query("SELECT count() FROM metric_values WHERE metric IN "
                              "('rsi_14','volatility_30d')", "CSV")).strip()
        assert left == "0"
        assert _market_caps(sess, "AAA")


#: Nebius (NBIS), as filed: the FY2025 10-K (2026-04-30, cover 253,016,971
#: dated 2026-04-30, landed on its fiscal year) and the 6-K releases since.
#: Q4 2025's net income is derived from the year less three quarters and
#: became known only on 2026-05-20, after the Q1 2026 release.
_NBIS_ROWS = [
    ("2025-12-31", "annual", "revenue", 529.8e6, "2026-04-30", "2026-04-30", "Revenues"),
    ("2025-12-31", "annual", "net_income", 82.5e6, "2026-04-30", "2026-04-30", "NetIncomeLoss"),
    ("2025-12-31", "annual", "shares_diluted", 247679946, "2026-04-30", "2026-04-30", "x"),
    ("2025-12-31", "annual", "shares_basic", 242531291, "2026-04-30", "2026-04-30", "x"),
    ("2025-12-31", "annual", "stockholders_equity", 4594e6, "2026-04-30", "2026-04-30", "x"),
    ("2025-12-31", "annual", "shares_outstanding", 253016971, "2026-05-22", "2026-04-30",
     "EntityCommonStockSharesOutstanding"),
    ("2025-06-30", "quarterly", "revenue", 105.1e6, "2025-08-07", "2025-08-07", "6-K:a"),
    ("2025-06-30", "quarterly", "net_income", 584.4e6, "2025-08-07", "2025-08-07", "6-K:a"),
    ("2025-09-30", "quarterly", "revenue", 146.1e6, "2025-11-12", "2025-11-12", "6-K:b"),
    ("2025-09-30", "quarterly", "net_income", -119.6e6, "2025-11-12", "2025-11-12", "6-K:b"),
    ("2025-12-31", "quarterly", "revenue", 227.7e6, "2026-02-12", "2026-02-12", "6-K:c"),
    ("2025-12-31", "quarterly", "net_income", -268.8e6, "2026-05-20", "2026-05-20",
     "6-K:NetIncomeLoss-Q1..Q3"),
    ("2026-03-31", "quarterly", "revenue", 399.0e6, "2026-05-13", "2026-05-13", "6-K:d"),
    ("2026-03-31", "quarterly", "net_income", 621.2e6, "2026-05-13", "2026-05-13", "6-K:d"),
    ("2026-03-31", "quarterly", "shares_basic", 258298911, "2026-05-13", "2026-05-13", "6-K:d"),
    ("2026-03-31", "quarterly", "shares_diluted", 308971701, "2026-05-13", "2026-05-13", "6-K:d"),
    ("2026-06-30", "quarterly", "revenue", 582.3e6, "2026-08-12", "2026-08-12", "6-K:e"),
    ("2026-06-30", "quarterly", "net_income", -190.4e6, "2026-08-12", "2026-08-12", "6-K:e"),
    ("2026-06-30", "quarterly", "shares_basic", 280381615, "2026-08-12", "2026-08-12", "6-K:e"),
    ("2026-06-30", "quarterly", "shares_diluted", 280381615, "2026-08-12", "2026-08-12", "6-K:e"),
]


def _nbis_session():
    from chdb import session as chs

    sess = chs.Session()
    for ddl in _DDL:
        sess.query(ddl)
    sess.query("INSERT INTO financials_std VALUES " + ",".join(
        f"('NBIS','{pe}','{pt}','{f}',{v},'{fd}','{ff}','{t}')"
        for pe, pt, f, v, fd, ff, t in _NBIS_ROWS))
    return sess


def test_a_6k_filers_release_is_valued_on_its_released_earnings_and_share_count():
    """Nebius's P/E read 424x on 9 November 2026: the release rows of the
    annual path kept the FY2025 10-K's EPS (82.5M / 247.7M = 0.333) although
    the 6-Ks had filed every quarter's net income and, from 2026, its weighted
    counts. The trailing year from the releases, Q3'25 -119.6,
    Q4'25 -268.8, Q1'26 621.2, Q2'26 -190.4 = 42.4M over the Q2 count of
    280.4M, so EPS 0.151 (P/E ~935 at $141.42). A release whose trailing net
    income was not all public by its date keeps the year's EPS."""
    sess = _nbis_session()
    try:
        rows = str(sess.query(
            "SELECT filed, round(ttm_eps, 4), shares_outstanding, weighted_basic, count_end "
            f"FROM ({compute._fundamentals_snapshot_sql()}) WHERE symbol = 'NBIS' ORDER BY filed",
            "CSV")).strip()
    finally:
        sess.close()
    got = [r.replace('"', "").split(",") for r in rows.splitlines()]
    assert got == [
        ["2026-04-30", "0.3331", "247679946", "242531291", "2025-12-31"],
        # Q4 2025's net income came out on 20 May: the year's EPS, the quarter's counts.
        ["2026-05-13", "0.3331", "308971701", "258298911", "2026-03-31"],
        ["2026-08-12", "0.1512", "280381615", "280381615", "2026-06-30"],
    ], rows


def test_a_6k_filers_market_value_moves_off_a_cover_two_quarters_stale():
    """Nebius's market cap read $35.8bn on 253.0M shares: the 10-K cover of
    30 April 2026, while its Q2 2026 6-K (12 August) had 280.4M weighted basic
    shares (Class A + B and NVIDIA's pre-funded warrants). A cover older than
    the counts' quarter by more than STALE_COVER_DAYS gives way to a higher
    basic count; after the Q1 release (90 days on) it still stands."""
    sess = _nbis_session()
    try:
        _value_nbis(sess)
    finally:
        sess.close()


def _value_nbis(sess):
    sess.query("INSERT INTO price_marks VALUES ('NBIS','2026-06-30',100,120,0.0,'sec_13f'),"
               "('NBIS','2026-09-30',141.415,120,0.0,'sec_13f')")
    compute.materialize(_Client(sess), metrics=["market_cap", "pe_ratio"])

    def val(metric, dt):
        return float(str(sess.query(f"SELECT round(value, 2) FROM metric_values "
                                    f"WHERE metric='{metric}' AND symbol='NBIS' AND dt='{dt}'",
                                    "CSV")).strip())
    assert val("market_cap", "2026-06-30") == 100 * 253016971
    assert val("market_cap", "2026-09-30") == round(141.415 * 280381615, 2)
    assert val("pe_ratio", "2026-09-30") == round(141.415 / (42.4e6 / 280381615), 2)


#: ASML, in USD as stored: the FY2025 20-F (2026-02-25) and the 6-K releases
#: around it, whose statements are images, so each files only the summary
#: table's lines and no share count.
_ASML_ROWS = [
    ("2025-12-31", "annual", "revenue", 36913.5e6, "2026-02-25", "2026-02-25", "Revenues"),
    ("2025-12-31", "annual", "net_income", 10858.5e6, "2026-02-25", "2026-02-25", "NetIncomeLoss"),
    ("2025-12-31", "annual", "shares_diluted", 388.9e6, "2026-02-25", "2026-02-25", "x"),
    ("2025-12-31", "annual", "shares_basic", 388.3e6, "2026-02-25", "2026-02-25", "x"),
    ("2025-12-31", "annual", "stockholders_equity", 23044.3e6, "2026-02-25", "2026-02-25", "x"),
    ("2025-12-31", "quarterly", "revenue", 11306.1e6, "2026-01-28", "2026-01-28", "6-K:c"),
    ("2025-12-31", "quarterly", "net_income", 3304.1e6, "2026-01-28", "2026-01-28", "6-K:c"),
    ("2026-03-31", "quarterly", "revenue", 10261.1e6, "2026-04-15", "2026-04-15", "6-K:d"),
    ("2026-03-31", "quarterly", "net_income", 3226.8e6, "2026-04-15", "2026-04-15", "6-K:d"),
    ("2026-06-30", "quarterly", "revenue", 10843.1e6, "2026-07-15", "2026-07-15", "6-K:e"),
    ("2026-06-30", "quarterly", "net_income", 3392.7e6, "2026-07-15", "2026-07-15", "6-K:e"),
    ("2026-09-30", "quarterly", "revenue", 13424.1e6, "2026-10-14", "2026-10-14", "6-K:f"),
    ("2026-09-30", "quarterly", "net_income", 5709.5e6, "2026-10-14", "2026-10-14", "6-K:f"),
    ("2025-09-30", "quarterly", "revenue", 8779.3e6, "2025-10-15", "2025-10-15", "6-K:b"),
    ("2025-09-30", "quarterly", "net_income", 2482.2e6, "2025-10-15", "2025-10-15", "6-K:b"),
    ("2025-06-30", "quarterly", "revenue", 8714.8e6, "2025-07-16", "2025-07-16", "6-K:a"),
    ("2025-06-30", "quarterly", "net_income", 2594.5e6, "2025-07-16", "2025-07-16", "6-K:a"),
]


def test_a_release_without_a_share_count_puts_its_earnings_over_the_years_count():
    """ASML's P/E read 47.6x on FY2025's net income while its releases had
    filed every quarter since: the release rows kept the 20-F's EPS because no
    release filed a diluted count. Its trailing net income goes over the year's
    diluted count instead."""
    from chdb import session as chs

    sess = chs.Session()
    try:
        for ddl in _DDL:
            sess.query(ddl)
        sess.query("INSERT INTO financials_std VALUES " + ",".join(
            f"('ASML','{pe}','{pt}','{f}',{v},'{fd}','{ff}','{t}')"
            for pe, pt, f, v, fd, ff, t in _ASML_ROWS))
        rows = str(sess.query(
            "SELECT filed, round(ttm_eps, 2), shares_outstanding "
            f"FROM ({compute._fundamentals_snapshot_sql()}) WHERE symbol = 'ASML' ORDER BY filed",
            "CSV")).strip()
    finally:
        sess.close()
    got = [r.replace('"', "").split(",") for r in rows.splitlines()]
    def eps(*q):
        return str(round(sum(q) * 1e6 / 388.9e6, 2))
    assert got == [
        ["2026-02-25", eps(10858.5), "388900000"],
        ["2026-04-15", eps(2594.5, 2482.2, 3304.1, 3226.8), "388900000"],
        ["2026-07-15", eps(2482.2, 3304.1, 3226.8, 3392.7), "388900000"],
        ["2026-10-14", eps(3304.1, 3226.8, 3392.7, 5709.5), "388900000"],
    ], rows
