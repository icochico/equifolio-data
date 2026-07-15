"""Stability executors: 1 - CV over a trailing 20-quarter window."""
from __future__ import annotations

import executors as E


def test_all_stability_render_with_min_periods_guard() -> None:
    for mid in ["margin_stability", "fcf_stability", "eps_stability",
                "revenue_stability", "growth_consistency_score"]:
        sql = E.render(mid)
        assert f"AS {mid}" in sql
        assert "ROWS BETWEEN 19 PRECEDING AND CURRENT ROW" in sql
        assert ">= 12" in sql  # minimum usable periods


def test_direct_stability_uses_stddev_over_mean() -> None:
    sql = E.render("margin_stability")
    assert "stddevPop(m) OVER w20" in sql
    assert "operating_income / nullIf(revenue, 0)" in sql


def test_growth_based_stability_uses_yoy_series() -> None:
    for mid in ["revenue_stability", "growth_consistency_score"]:
        sql = E.render(mid)
        assert "lagInFrame(cur, 4)" in sql  # embeds the YoY-growth series


def test_growth_consistency_is_a_fraction() -> None:
    sql = E.render("growth_consistency_score")
    assert "sum(g > 0) OVER w20 / count(g) OVER w20" in sql
