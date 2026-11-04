"""Return-on-capital executor renders correct-shaped window SQL."""
from __future__ import annotations

import executors as E
import pytest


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


def test_the_average_balance_begins_a_year_before_the_period_ends() -> None:
    """The registry's ROE is the year's net income over (begin + end) / 2 of
    equity, begin being a year earlier. The window's first row is three
    quarters back, so NVDA's ROE read 110.9% against 117.2% on a year-ago
    begin. With no fifth quarter, the old reading stands rather than none."""
    import json

    chdb = pytest.importorskip("chdb")
    from chdb import session

    s = session.Session()
    s.query("DROP DATABASE IF EXISTS avgbal")
    s.query("CREATE DATABASE avgbal ENGINE = Atomic")
    s.query("USE avgbal")
    s.query("CREATE TABLE financials_q (symbol String, period_end Date, net_income Nullable(Float64), "
            "stockholders_equity Nullable(Float64)) ENGINE = Memory")
    s.query("INSERT INTO financials_q VALUES ('A','2025-03-31',10,100),('A','2025-06-30',10,110),"
            "('A','2025-09-30',10,120),('A','2025-12-31',10,130),('A','2026-03-31',10,140),"
            "('B','2025-06-30',10,110),('B','2025-09-30',10,120),('B','2025-12-31',10,130),"
            "('B','2026-03-31',10,140)")
    out = str(s.query(E.render("roe"), "JSONEachRow")).strip().splitlines()
    roe = {(r["symbol"], r["period_end"]): r["roe"] for r in map(json.loads, out)}
    assert roe[("A", "2026-03-31")] == pytest.approx(40 / 120 * 100)   # begin 100, a year back
    assert roe[("B", "2026-03-31")] == pytest.approx(40 / 125 * 100)   # no fifth quarter: as before


def test_every_executor_defines_the_windows_it_reads() -> None:
    for mid in E.EXECUTORS:
        sql = E.render(mid)
        for w in ("w4", "w5"):
            if f"OVER {w}" in sql:
                assert f"{w} AS" in sql, f"{mid} reads {w} without defining it"
