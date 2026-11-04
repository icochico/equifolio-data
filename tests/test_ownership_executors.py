"""13F institutional executors render correct aggregation SQL."""
from __future__ import annotations

import executors as E


def test_holders_count_distinct() -> None:
    sql = E.render("institutional_holders_count")
    assert "uniqExact(holder_cik)" in sql
    assert "institutional_holdings" in sql


def test_ownership_pct_asof_join_on_shares() -> None:
    sql = E.render("institutional_ownership_pct")
    assert "ASOF LEFT JOIN so AS s" in sql
    assert "a.period_end >= s.period_end" in sql  # latest shares <= quarter


def test_ownership_pct_reads_shares_from_the_filings_not_the_empty_table() -> None:
    """`shares_outstanding` the table was never populated; the figure is a
    standardised fact from every filer's cover page. Joining the table gave
    every symbol zero rows with the input one WHERE clause away."""
    sql = E.render("institutional_ownership_pct")
    assert "FROM financials_std" in sql
    assert "statement = 'dei'" in sql and "field = 'shares_outstanding'" in sql
    assert "ASOF LEFT JOIN shares_outstanding" not in sql


def test_ownership_pct_denominator_is_point_in_time() -> None:
    """A restated cover-page share count supersedes the original."""
    sql = E.render("institutional_ownership_pct")
    assert "argMax(value, filed)" in sql


def test_net_flow_is_qoq_among_filers_reporting_both_quarters() -> None:
    sql = E.render("institutional_net_flow")
    assert "lagInFrame(toNullable(period_end))" in sql
    assert "SELECT DISTINCT holder_cik, period_end FROM institutional_holdings" in sql


def test_concentration_top10() -> None:
    sql = E.render("ownership_concentration")
    assert "row_number()" in sql
    assert "rn <= 10" in sql


# --- quarters still filling up ---------------------------------------------

def test_ownership_metrics_skip_a_quarter_that_is_still_filling_up() -> None:
    """13F-HR is due 45 days after quarter-end and the bulk windows lag further,
    so the newest quarter present holds a handful of early filers. Computing
    over it reported Apple at 4.0% institutional ownership against a true 63.8%."""
    for metric in ("institutional_holders_count", "institutional_ownership_pct",
                   "institutional_net_flow", "ownership_concentration",
                   "institutional_new_positions", "institutional_closed_positions"):
        sql = E.render(metric)
        assert "filers >= peak / 2" in sql, f"{metric} reads unsettled quarters"


def test_settledness_is_measured_per_symbol() -> None:
    """Coverage differs by security — a thinly held name has fewer filers in
    every quarter, so a global filer threshold would erase it entirely."""
    sql = E.render("institutional_ownership_pct")
    assert "max(filers) OVER (PARTITION BY symbol)" in sql


def test_no_13f_quarter_is_read_before_its_filings_are_due() -> None:
    """The filer count admitted 30 September 2026 on 4 November, before the
    large managers filed: MU read 5.4% institutional ownership, MRVL 5.6%
    against 79.3% at 30 June. A quarter waits for its 45-day deadline."""
    for metric in ("institutional_holders_count", "institutional_ownership_pct",
                   "institutional_net_flow", "ownership_concentration",
                   "institutional_new_positions", "institutional_closed_positions"):
        sql = E.render(metric)
        assert f"period_end <= today() - {E.THIRTEEN_F_DUE_DAYS}" in sql, metric
    assert f"addDays(period_end, {E.THIRTEEN_F_DUE_DAYS}) <=" in E.render("smart_money_score")
