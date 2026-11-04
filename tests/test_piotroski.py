"""Piotroski F-Score: 9 YoY signals summed, guarded on 8 quarters of history."""
from __future__ import annotations

import executors as E


def test_renders_nine_signals() -> None:
    sql = E.render("piotroski_f_score")
    # 9 signals, each wrapped in ifNull(..., 0)
    assert sql.count("ifNull(") == 9
    assert "AS piotroski_f_score" in sql


def test_yoy_lags_all_ratios_by_four_quarters() -> None:
    sql = E.render("piotroski_f_score")
    for r in ["roa", "leverage", "current_ratio", "shares_diluted",
              "gross_margin", "asset_turnover"]:
        assert f"lagInFrame({r}, 4) OVER wsym AS {r}_prev" in sql


def test_guards_on_full_year_and_prior_year() -> None:
    sql = E.render("piotroski_f_score")
    assert "count(*) OVER w4 = 4" in sql       # full trailing year for TTM
    assert "full AND full_prev AND roa_prev IS NOT NULL" in sql  # a prior year to compare to
    # Both years carry their figures, not just four rows (Nebius read 0/9).
    assert "count(net_income) OVER w4 = 4 AND count(operating_cash_flow) OVER w4 = 4" in sql


def test_accrual_signal_ocf_gt_ni() -> None:
    assert "ifNull(ocf_ttm > ni_ttm, 0)" in E.render("piotroski_f_score")
