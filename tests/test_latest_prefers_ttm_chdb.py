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
