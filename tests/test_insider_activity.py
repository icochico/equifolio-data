"""Open-market insider buying and selling, bucketed by month."""
from __future__ import annotations

from src.api import queries


def test_only_open_market_decisions_are_counted():
    """A grant, an option exercise and a tax withholding are real filings, but
    none is a decision to buy or sell at the market. Forms 4 for a large company
    are dominated by exactly those codes, so mixing them into a net figure turns
    routine compensation into apparent conviction."""
    sql, _ = queries.insider_activity("AAPL")
    assert "code IN ('P', 'S')" in sql
    assert "sumIf(value, code = 'P')" in sql
    assert "sumIf(value, code = 'S')" in sql


def test_breadth_counts_insiders_not_filings():
    """One officer disposing through eight tranches in a day is one seller;
    counting rows would read as a boardroom stampede."""
    sql, _ = queries.insider_activity("AAPL")
    assert "uniqExactIf(insider_name, code = 'P')" in sql
    assert "uniqExactIf(insider_name, code = 'S')" in sql
    assert "countIf(code = 'S')" not in sql


def test_the_window_is_measured_in_whole_months():
    """A bucket that starts mid-month would put a part-month beside full ones
    and read as a collapse in activity."""
    sql, params = queries.insider_activity("AAPL", months=36)
    assert "toStartOfMonth(txn_date) AS month" in sql
    assert "toStartOfMonth(        subtractMonths(today(), {months:UInt16}))" in sql
    assert params["months"] == 36


def test_a_plans_history_floor_still_applies():
    """The window argument must not become a way past the entitlement."""
    sql, params = queries.insider_activity("AAPL", months=120, since="2024-01-01")
    assert "AND txn_date >= {since:Date}" in sql
    assert params["since"] == "2024-01-01"


def test_dedup_is_forced_rather_than_left_to_a_merge():
    """ReplacingMergeTree collapses copies on a background merge that may not
    have run; re-ingesting one filing would otherwise double a month's total."""
    sql, _ = queries.insider_activity("AAPL")
    assert "insider_transactions FINAL" in sql


def test_quiet_months_are_absent_rather_than_zero_filled():
    """A month with no open-market activity and a month outside our coverage
    are different facts, and the caller can only tell them apart if the second
    one is missing rather than zero."""
    sql, _ = queries.insider_activity("AAPL")
    assert "WITH FILL" not in sql
