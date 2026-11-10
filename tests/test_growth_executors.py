"""Growth/CAGR executors render correct-shaped time-lag SQL."""
from __future__ import annotations

import executors as E


def test_cagr_uses_lag_and_pow() -> None:
    sql = E.render("revenue_cagr_3y")
    assert "lagInFrame((revenue), 3)" in sql
    assert "pow(cur / prev, 1.0 / 3)" in sql
    assert "financials_a" in sql  # annual relation


def test_yoy_ttm_lags_the_trailing_year() -> None:
    sql = E.render("revenue_growth_yoy")
    assert "sum(revenue) OVER w4" in sql       # TTM flow
    assert "lagInFrame(cur, 4)" in sql          # vs a year ago
    assert "count(revenue) OVER w4 = 4" in sql  # four quarters of revenue itself
    assert "BETWEEN 350 AND 380" in sql          # the prior year a year back


def test_share_count_growth_is_yoy_point() -> None:
    sql = E.render("share_count_growth")
    # One share basis across splits, a year back.
    assert "f.shares_basic_on_basis AS cur_b, f.shares_diluted_on_basis AS cur_d" in sql
    assert "lagInFrame(cur_b, 4)" in sql and "lagInFrame(cur_d, 4)" in sql
    assert "abs(cur_d / cur_b - prev_d / prev_b) > 0.05" in sql


def test_fcf_cagr_inlines_fcf_definition() -> None:
    sql = E.render("fcf_cagr_3y")
    assert E.FCF in sql  # PP&E purchases plus capitalised software
