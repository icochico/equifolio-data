"""A metric declared TTM is read at its trailing year wherever a reader takes
"the latest value"; every other metric is read as before."""
import json

import pytest

chdb = pytest.importorskip("chdb")

from src.api import queries  # noqa: E402


@pytest.fixture(scope="module")
def s():
    from chdb import session
    s = session.Session()
    s.query("DROP DATABASE IF EXISTS latestttm")
    s.query("CREATE DATABASE latestttm ENGINE = Atomic")
    s.query("USE latestttm")
    s.query("CREATE TABLE metric_values (symbol String, metric String, dt Date, period_type String, "
            "value Float64, map_version String DEFAULT '', ingested_at DateTime DEFAULT now()) "
            "ENGINE=ReplacingMergeTree(ingested_at) ORDER BY (metric, symbol, period_type, dt)")
    # What the screen's common-stock filter reads (security_lines); empty here.
    for ddl in ("company_profiles (symbol String, cik UInt32)",
                "class_shares (symbol String, cik UInt64)",
                "snap_13f_holder_counts (symbol String, period_end Date, n UInt64)",
                "eod_bars (symbol String, dt Date, close Float64)",
                # The filings behind the grid: an earnings release's lines carry
                # an '8-K:<accession>' tag.
                "financials_std (symbol String, period_end Date, period_type String, "
                "field String, value Float64, filed Date, tag String)"):
        s.query(f"CREATE TABLE {ddl} ENGINE=MergeTree ORDER BY symbol")
    s.query("INSERT INTO metric_values (symbol, metric, dt, period_type, value) VALUES "
            # CRDO: its latest quarter's FCF and the trailing year, same date.
            "('CRDO','free_cash_flow','2026-08-01','quarterly',82.9),"
            "('CRDO','free_cash_flow','2026-08-01','ttm',438.6),"
            "('CRDO','free_cash_flow','2026-05-02','annual',400.0),"
            # A metric with only a quarterly grid (an executor's) is unaffected.
            "('CRDO','pe_ratio','2026-08-01','quarterly',61.3),"
            "('ZZZ','free_cash_flow','2026-08-01','quarterly',10.0),"
            "('ZZZ','free_cash_flow','2026-08-01','ttm',50.0),"
            # A margin the filer stopped tagging: its last value is two years old.
            "('NOC','gross_margin','2024-06-30','ttm',20.1),"
            "('NOC','pe_ratio','2026-08-01','quarterly',19.0)")
    return s


def _run(s, sql, params):
    for k, v in params.items():
        if isinstance(v, list):
            lit = "[" + ",".join(f"'{x}'" for x in v) + "]"
            for t in ("Array(String)",):
                sql = sql.replace("{" + k + ":" + t + "}", lit)
        else:
            for t in ("String", "UInt32", "Float64"):
                sql = sql.replace("{" + k + ":" + t + "}", f"'{v}'" if t == "String" else str(v))
    return [json.loads(l) for l in str(s.query(sql, "JSONEachRow")).splitlines() if l.strip()]


def test_compare_reads_a_ttm_metric_at_its_trailing_year(s):
    rows = {(r["symbol"], r["metric"]): r["v"] for r in _run(s, *queries.compare(["CRDO"], ["free_cash_flow", "pe_ratio"]))}
    assert rows[("CRDO", "free_cash_flow")] == 438.6
    assert rows[("CRDO", "pe_ratio")] == 61.3


def test_compare_dates_each_value_and_names_its_grid(s):
    """A latest value is up to 550 days old and may be a trailing year or a
    filed year; the reader is told which, and when, rather than left to read
    it as the latest quarter."""
    rows = {(r["symbol"], r["metric"]): (r["d"], r["pt"])
            for r in _run(s, *queries.compare(["CRDO"], ["free_cash_flow", "pe_ratio"]))}
    assert rows[("CRDO", "free_cash_flow")] == ("2026-08-01", "ttm")
    assert rows[("CRDO", "pe_ratio")] == ("2026-08-01", "quarterly")


def test_rank_reads_the_trailing_year(s):
    rows = _run(s, *queries.rank("free_cash_flow", 10))
    assert [(r["symbol"], r["v"]) for r in rows] == [("CRDO", 438.6), ("ZZZ", 50.0)]


def test_screen_reads_the_trailing_year(s):
    sql, params, _ = queries.screen([("free_cash_flow", "gte", 100.0)])
    rows = _run(s, sql, params)
    assert [r["symbol"] for r in rows] == ["CRDO"]


def test_the_latest_point_for_explain_is_the_trailing_year(s):
    rows = _run(s, *queries.latest_metric_value("CRDO", "free_cash_flow"))
    assert rows[0]["value"] == 438.6 and rows[0]["period_type"] == "ttm"


def test_only_metrics_that_get_ttm_rows_are_preferred_so():
    ttm = queries.ttm_metrics()
    assert "free_cash_flow" in ttm and "fcf_margin" in ttm and "gross_margin" in ttm
    assert "pe_ratio" not in ttm and "roe" not in ttm


def test_a_years_old_filed_year_is_no_latest_value(s):
    # Without a trailing-year row (a gap in the quarters, or before the first
    # compute), CRDO read its 2023 fiscal year as its free cash flow.
    s.query("INSERT INTO metric_values (symbol, metric, dt, period_type, value) VALUES "
            "('OLD','free_cash_flow','2023-04-29','annual',-46.3),"
            "('OLD','free_cash_flow','2026-08-01','quarterly',82.9)")
    rows = {(r["symbol"], r["metric"]): r["v"] for r in _run(s, *queries.compare(["OLD"], ["free_cash_flow"]))}
    assert ("OLD", "free_cash_flow") not in rows


def test_a_value_years_old_is_not_the_latest(s):
    """Northrop's gross margin stopped in 2024 when it moved cost of sales to
    custom tags; served as current it was two years stale."""
    rows = {(r["symbol"], r["metric"]): r["v"]
            for r in _run(s, *queries.compare(["NOC"], ["gross_margin", "pe_ratio"]))}
    assert ("NOC", "gross_margin") not in rows
    assert rows[("NOC", "pe_ratio")] == 19.0


def test_a_multiple_the_last_price_could_not_make_is_no_latest_value(s):
    """VIAV's P/E stopped once its trailing EPS turned negative; its last one,
    308 on 28 January, was served beside a 2 November market cap as current."""
    s.query("INSERT INTO metric_values (symbol, metric, dt, period_type, value) VALUES "
            "('VIAV','market_cap','2026-01-28','quarterly',4000.0),"
            "('VIAV','pe_ratio','2026-01-28','quarterly',308.4),"
            "('VIAV','market_cap','2026-11-02','quarterly',6858.0),"
            "('VIAV','price_to_sales','2026-11-02','quarterly',4.5)")
    rows = {(r["symbol"], r["metric"]): r["v"]
            for r in _run(s, *queries.compare(["VIAV"], ["pe_ratio", "price_to_sales", "market_cap"]))}
    assert ("VIAV", "pe_ratio") not in rows
    assert rows[("VIAV", "price_to_sales")] == 4.5 and rows[("VIAV", "market_cap")] == 6858.0
    assert "VIAV" not in [r["symbol"] for r in _run(s, *queries.rank("pe_ratio", 50))]


def test_a_ratio_the_latest_quarter_could_not_make_is_no_latest_value(s):
    """A quarterly ratio that stopped a quarter before the company's latest
    one (FLNC's interest coverage, IREN's cash ratio) is not its current
    value. The same grid's newest date decides, per company; an older filed
    year then stands."""
    s.query("INSERT INTO metric_values (symbol, metric, dt, period_type, value) VALUES "
            "('NBX','roe','2026-03-31','quarterly',-19.7),"
            "('NBX','gross_margin','2026-06-30','ttm',74.3),"
            "('NBX','gross_margin','2026-06-30','quarterly',77.0),"
            "('NBX','roe','2025-12-31','annual',2.0),"
            "('NBX','gross_margin','2025-12-31','annual',70.0)")
    rows = {(r["symbol"], r["metric"]): (r["v"], r["pt"])
            for r in _run(s, *queries.compare(["NBX"], ["roe", "gross_margin"]))}
    assert rows[("NBX", "gross_margin")] == (74.3, "ttm")
    # The quarterly ROE is stale; the filed year, the newest annual date, stands.
    assert rows[("NBX", "roe")] == (2.0, "annual")


def test_a_value_that_is_not_a_number_is_no_latest_value(s):
    """ARM's debt-to-equity is stored as NaN (no borrowings) and was served."""
    s.query("INSERT INTO metric_values (symbol, metric, dt, period_type, value) VALUES "
            "('ARMX','debt_to_equity','2026-03-31','quarterly',0.0),"
            "('ARMX','debt_to_equity','2026-06-30','quarterly',nan),"
            "('ARMX','current_ratio','2026-06-30','quarterly',5.25)")
    rows = {(r["symbol"], r["metric"]) for r in _run(s, *queries.compare(["ARMX"], ["debt_to_equity", "current_ratio"]))}
    assert rows == {("ARMX", "current_ratio")}, "neither the NaN nor the quarter before it"


def test_a_filed_year_is_no_latest_value_once_a_newer_trailing_year_is_not_meaningful(s):
    """CleanSpark's net debt / EBITDA: 1.17 for fiscal 2025 (30 September),
    then NaN for each trailing year since, its EBITDA negative. compare served
    the fiscal year as current. Cipher's FCF margin likewise read -311% for
    2025 against about -2,100% (out of range, NaN) on its September 2026
    trailing year. A filed year stands only where no trailing year is newer."""
    s.query("INSERT INTO metric_values (symbol, metric, dt, period_type, value) VALUES "
            "('CLSKX','debt_to_ebitda','2025-09-30','annual',1.1662),"
            "('CLSKX','debt_to_ebitda','2025-09-30','ttm',1.1662),"
            "('CLSKX','debt_to_ebitda','2025-12-31','ttm',7.5451),"
            "('CLSKX','debt_to_ebitda','2026-06-30','ttm',nan),"
            "('CLSKX','debt_to_ebitda','2026-06-30','quarterly',nan),"
            "('CIFRX','fcf_margin','2025-12-31','annual',-311.3757),"
            "('CIFRX','fcf_margin','2025-12-31','ttm',-311.3757),"
            "('CIFRX','fcf_margin','2026-06-30','ttm',-780.3185),"
            "('CIFRX','fcf_margin','2026-09-30','ttm',nan),"
            "('CIFRX','gross_margin','2026-09-30','ttm',40.0)")
    sql, params = queries.compare(["CLSKX", "CIFRX"],
                                  ["debt_to_ebitda", "fcf_margin", "gross_margin"])
    rows = {(r["symbol"], r["metric"]) for r in _run(s, sql, params)}
    assert rows == {("CIFRX", "gross_margin")}
    sql, params, _ = queries.screen([("debt_to_ebitda", "lte", 3.0)])
    assert "CLSKX" not in [r["symbol"] for r in _run(s, sql, params)]


def test_a_13f_quarter_not_yet_due_is_neither_latest_nor_charted(s):
    """Ownership computed on 30 September 2026's early filers (MU 5.4%,
    against ~79% in June) was stored before the 45-day deadline; no reader
    serves a quarter until its filings are due."""
    from datetime import date, timedelta

    from metrics.engine.executors import THIRTEEN_F_DUE_DAYS
    recent = (date.today() - timedelta(days=THIRTEEN_F_DUE_DAYS - 15)).isoformat()
    settled = (date.today() - timedelta(days=THIRTEEN_F_DUE_DAYS + 80)).isoformat()
    s.query("INSERT INTO metric_values (symbol, metric, dt, period_type, value) VALUES "
            f"('MUX','institutional_ownership_pct','{settled}','quarterly',79.3),"
            f"('MUX','institutional_ownership_pct','{recent}','quarterly',5.4)")
    rows = {(r["symbol"], r["metric"]): r["v"]
            for r in _run(s, *queries.compare(["MUX"], ["institutional_ownership_pct"]))}
    assert rows[("MUX", "institutional_ownership_pct")] == 79.3
    series = [r["value"] for r in _run(s, *queries.metric_series("MUX", "institutional_ownership_pct"))]
    assert series == [79.3]


def test_a_symbol_scoped_latest_read_scans_only_those_symbols():
    """The grid's subqueries (each company's newest filing date and newest
    market cap) read every symbol's rows for a one-symbol request."""
    sql, _ = queries.compare(["CRDO"], ["free_cash_flow"])
    assert sql.count("symbol IN {syms:Array(String)}") == 7, "outer read + six subqueries"
    sql, _ = queries.latest_metric_value("CRDO", "free_cash_flow")
    assert sql.count("symbol = {symbol:String}") == 7


def test_a_series_point_rewritten_before_a_merge_is_served_once(s):
    """A symbol-scoped metrics run rewrites the ownership family for every
    symbol and no longer merges the table; until a background merge, each
    point stood twice, the old value beside the new."""
    s.query("INSERT INTO metric_values (symbol, metric, dt, period_type, value, ingested_at) VALUES "
            "('DUPX','roe','2026-03-31','quarterly',10.0,'2026-11-01 00:00:00'),"
            "('DUPX','roe','2026-06-30','quarterly',11.0,'2026-11-01 00:00:00')")
    s.query("INSERT INTO metric_values (symbol, metric, dt, period_type, value, ingested_at) VALUES "
            "('DUPX','roe','2026-06-30','quarterly',12.0,'2026-11-02 00:00:00')")
    got = [(r["dt"], r["value"], r["period_type"])
           for r in _run(s, *queries.metric_series("DUPX", "roe"))]
    assert got == [("2026-03-31", 10.0, "quarterly"), ("2026-06-30", 12.0, "quarterly")]


FSTD = "INSERT INTO financials_std (symbol, period_end, period_type, field, value, filed, tag) "


def _ago(days: int) -> str:
    from datetime import date, timedelta
    return (date.today() - timedelta(days=days)).isoformat()


def _crwv(s, sym: str, release_filed: int, q3_10q: bool = False) -> None:
    """CoreWeave as filed: total debt from the 10-Qs to 30 June ($35,551M),
    then an earnings release for 30 September with its balance sheet but no
    debt line. Dates relative to today: the second quarter ~4.5 months back,
    the third ~1.5, the year end ~10.5."""
    fy, q1, q2, q3 = _ago(315), _ago(225), _ago(133), _ago(max(41, release_filed + 20))
    s.query("INSERT INTO metric_values (symbol, metric, dt, period_type, value) VALUES "
            f"('{sym}','total_debt','{fy}','annual',21373),"
            f"('{sym}','total_debt','{fy}','quarterly',21373),"
            f"('{sym}','total_debt','{q1}','quarterly',24859),"
            f"('{sym}','total_debt','{q2}','quarterly',35551),"
            f"('{sym}','current_ratio','{fy}','annual',0.4555),"
            f"('{sym}','current_ratio','{q2}','quarterly',0.4551),"
            f"('{sym}','current_ratio','{q3}','quarterly',0.4431)")
    s.query(FSTD + "VALUES "
            f"('{sym}','{q2}','quarterly','debt_total',35551,'{_ago(90)}',"
            "'DebtInstrumentCarryingAmount'),"
            f"('{sym}','{q2}','quarterly','current_assets',9520,'{_ago(90)}','AssetsCurrent'),"
            f"('{sym}','{q3}','quarterly','current_assets',10806,'{_ago(release_filed)}',"
            "'8-K:0001769628-26-000461'),"
            f"('{sym}','{q3}','quarterly','total_assets',91481,'{_ago(release_filed)}',"
            "'8-K:0001769628-26-000461')")
    if q3_10q:
        s.query(FSTD + f"VALUES ('{sym}','{q3}','quarterly','current_assets',10806,"
                f"'{_ago(1)}','AssetsCurrent')")


def test_an_earnings_release_does_not_make_the_last_10q_stale(s):
    """CoreWeave's release for 30 September carried no debt line, and its 10-Q
    was not yet filed: the grid's newest quarter became the release's, the
    June total debt ($35,551M) was dropped as stale, and every reader served
    the December 2025 annual ($21,373M). Until the quarter's 10-Q, a
    release-only date makes no filed value stale; its own lines stand."""
    _crwv(s, "CRWVX", release_filed=1)
    q2, q3 = _ago(133), _ago(41)
    rows = {(r["symbol"], r["metric"]): (r["v"], r["d"], r["pt"])
            for r in _run(s, *queries.compare(["CRWVX"], ["total_debt", "current_ratio"]))}
    assert rows[("CRWVX", "total_debt")] == (35551, q2, "quarterly")
    assert rows[("CRWVX", "current_ratio")] == (0.4431, q3, "quarterly")
    got = _run(s, *queries.latest_metric_value("CRWVX", "total_debt"))
    assert (got[0]["value"], got[0]["dt"]) == (35551, q2)
    ranked = _run(s, *queries.rank("total_debt", 50))
    assert ("CRWVX", 35551) in [(r["symbol"], r["v"]) for r in ranked]
    sql, params, _ = queries.screen([("total_debt", "gte", 30000.0)])
    assert "CRWVX" in [r["symbol"] for r in _run(s, sql, params)]


def test_once_the_10q_is_filed_a_line_it_lacks_is_stale_again(s):
    """The quarter's 10-Q filed without the line: FLNC's rule applies, and the
    newest filed year stands."""
    _crwv(s, "CRWVQ", release_filed=5, q3_10q=True)
    rows = {(r["symbol"], r["metric"]): (r["v"], r["pt"])
            for r in _run(s, *queries.compare(["CRWVQ"], ["total_debt", "current_ratio"]))}
    assert rows[("CRWVQ", "total_debt")] == (21373, "annual")
    assert rows[("CRWVQ", "current_ratio")] == (0.4431, "quarterly")


def test_a_release_whose_10q_never_came_counts_after_the_grace(s):
    """A release older than RELEASE_GRACE_DAYS with no 10-Q behind it is the
    company's latest quarter like any other."""
    _crwv(s, "CRWVL", release_filed=queries.RELEASE_GRACE_DAYS + 2)
    rows = {(r["symbol"], r["metric"]): (r["v"], r["pt"])
            for r in _run(s, *queries.compare(["CRWVL"], ["total_debt"]))}
    assert rows[("CRWVL", "total_debt")] == (21373, "annual")


def test_a_release_does_not_revive_a_ratio_that_stopped_before_the_last_10q(s):
    """FLNC's interest coverage stopped a year before its latest 10-Q; a newer
    earnings release leaves the 10-Q's quarter the grid's newest, and the
    stopped ratio still is not current."""
    old, last, rel = _ago(400), _ago(130), _ago(40)
    s.query("INSERT INTO metric_values (symbol, metric, dt, period_type, value) VALUES "
            f"('FLNCX','interest_coverage','{old}','quarterly',3.1),"
            f"('FLNCX','current_ratio','{last}','quarterly',1.6),"
            f"('FLNCX','current_ratio','{rel}','quarterly',1.7)")
    s.query(FSTD + "VALUES "
            f"('FLNCX','{last}','quarterly','current_assets',1,'{_ago(90)}','AssetsCurrent'),"
            f"('FLNCX','{rel}','quarterly','current_assets',1,'{_ago(2)}',"
            "'8-K:0000000000-26-000001')")
    rows = {(r["symbol"], r["metric"]): r["v"]
            for r in _run(s, *queries.compare(["FLNCX"], ["interest_coverage", "current_ratio"]))}
    assert ("FLNCX", "interest_coverage") not in rows
    assert rows[("FLNCX", "current_ratio")] == 1.7
