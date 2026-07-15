"""Return-on-capital executor renders correct-shaped window SQL."""
from __future__ import annotations

import executors as E


def test_return_family_renders() -> None:
    for mid in ["roe", "roa", "roce", "roic"]:
        sql = E.render(mid)
        assert f"AS {mid}" in sql
        assert "OVER w4" in sql
        assert "count(*) OVER w4 = 4" in sql  # requires a full trailing year


def test_roe_uses_ttm_flow_over_avg_balance() -> None:
    sql = E.render("roe")
    assert "sum(net_income) OVER w4" in sql          # TTM flow
    assert "first_value(stockholders_equity) OVER w4" in sql  # (begin+end)/2 avg


def test_roic_includes_nopat_and_invested_capital() -> None:
    sql = E.render("roic")
    assert "income_tax_expense" in sql               # effective tax -> NOPAT
    assert "debt_current + debt_noncurrent + stockholders_equity - cash" in sql
