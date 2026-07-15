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
