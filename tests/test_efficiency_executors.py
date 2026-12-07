"""Efficiency executors: TTM flow / average balance, days, and the cycle."""
from __future__ import annotations

import executors as E


def test_turnovers_flow_over_avg_balance() -> None:
    at = E.render("asset_turnover")
    assert "sum(revenue) OVER w4" in at
    assert "first_value(total_assets) OVER w4" in at  # (begin+end)/2
    assert "count(*) OVER w4 = 4" in at


def test_days_metrics_use_365_and_avg_balance() -> None:
    for mid, bal in [("days_sales_outstanding", "receivables"),
                     ("days_inventory", "inventory"), ("days_payable", "payables")]:
        sql = E.render(mid)
        assert "365 *" in sql
        assert f"first_value({bal}) OVER w4" in sql


def test_cash_conversion_cycle_is_dso_plus_dio_minus_dpo() -> None:
    sql = E.render("cash_conversion_cycle")
    assert sql.count("365 *") == 3
    assert ") + (" in sql and ") - (" in sql


def test_accrual_ratio_cashflow_based_scaled_percent() -> None:
    sql = E.render("accrual_ratio")
    assert "sum(net_income) OVER w4" in sql
    assert "sum(investing_cash_flow) OVER w4" in sql
    assert "* 100" in sql


def test_accrual_ratio_needs_four_quarters_of_cash_flow() -> None:
    """An earnings release carries the quarter's income but no cash-flow
    statement, and a windowed sum skips the missing quarter: NVDA's trailing
    year read four quarters of net income against three of cash flow, 68.1%
    instead of the prior quarter's 57.9%. With a cash-flow quarter missing the
    year is unknown, so the prior quarter's reading stands."""
    import json

    import pytest

    pytest.importorskip("chdb")
    from chdb import session

    s = session.Session()
    s.query("DROP DATABASE IF EXISTS accr")
    s.query("CREATE DATABASE accr ENGINE = Atomic")
    s.query("USE accr")
    s.query("CREATE TABLE financials_q (symbol String, period_end Date, net_income Nullable(Float64), "
            "operating_cash_flow Nullable(Float64), investing_cash_flow Nullable(Float64), "
            "total_assets Nullable(Float64)) ENGINE = Memory")
    s.query("INSERT INTO financials_q VALUES "
            "('A','2025-03-31',10,8,-2,100),('A','2025-06-30',10,8,-2,100),"
            "('A','2025-09-30',10,8,-2,100),('A','2025-12-31',10,8,-2,100),"
            # The release quarter: income and assets, no cash flow yet.
            "('A','2026-03-31',10,NULL,NULL,100)")
    out = str(s.query(E.render("accrual_ratio"), "JSONEachRow")).strip().splitlines()
    got = {r["period_end"]: r["accrual_ratio"] for r in map(json.loads, out)}
    assert got["2025-12-31"] == pytest.approx((40 - (32 - 8)) / 100 * 100)
    assert got["2026-03-31"] is None
