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
    assert "stockholders_equity - cash_and_equivalents" in sql


def test_roic_reads_a_debt_free_filer_as_debt_free() -> None:
    """Doximity files no debt line and no interest line. The bare sums made
    its invested capital and its EBIT NULL, so it had no ROIC at all."""
    sql = E.render("roic")
    assert "debt_total, 0)" in sql                   # no debt line is no debt
    assert "coalesce(interest_expense, 0)" in sql    # no interest line is none


def test_free_cash_flow_counts_capitalised_software() -> None:
    assert E.FCF == ("(operating_cash_flow - coalesce(capex + capitalized_software, "
                     "capex, capitalized_software))")
    for mid in ("fcf_cagr_3y", "rule_of_40", "fcf_stability"):
        assert "capitalized_software" in E.render(mid), mid
