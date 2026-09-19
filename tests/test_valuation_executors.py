"""Tier-2 valuation executors: price x latest-filed fundamentals via ASOF join."""
from __future__ import annotations

import executors as E

TIER2 = [
    "market_cap", "enterprise_value", "pe_ratio", "ev_ebitda", "ev_revenue",
    "price_to_sales", "price_to_book", "price_to_fcf", "fcf_yield",
    "dividend_yield", "altman_z_score",
]


def test_all_tier2_render_with_asof_lookahead_guard() -> None:
    for mid in TIER2:
        sql = E.render(mid)
        assert f"AS {mid}" in sql
        assert "ASOF LEFT JOIN (" in sql and "FROM fundamentals_snapshot" in sql
        assert "p.dt >= f.filed" in sql  # only fundamentals known by the price date


def test_a_filing_date_resolves_to_its_latest_period() -> None:
    # Several fiscal years filed on one date (a 20-F's comparatives) must not
    # tie in the ASOF join: the latest period reported on that date wins.
    sql = E.render("price_to_sales")
    assert "ORDER BY symbol, filed, period_end DESC" in sql
    assert "LIMIT 1 BY symbol, filed" in sql


def test_pe_guards_negative_earnings() -> None:
    assert "if(f.ttm_eps > 0, p.close / f.ttm_eps, NULL)" in E.render("pe_ratio")


def test_ev_uses_market_cap_plus_net_debt() -> None:
    assert "(p.close * f.shares_outstanding) + f.net_debt" in E.render("enterprise_value")


def test_altman_z_has_five_terms() -> None:
    sql = E.render("altman_z_score")
    for coef in ["1.2 *", "1.4 *", "3.3 *", "0.6 *", "1.0 *"]:
        assert coef in sql


def test_ownership_sums_read_deduplicated_holdings() -> None:
    # Reloaded partitions leave duplicate rows until ReplacingMergeTree merges;
    # every executor summing shares must read FINAL.
    for mid in ("institutional_ownership_pct", "smart_money_score"):
        sql = E.render(mid)
        assert "institutional_holdings AS h FINAL" in sql or "institutional_holdings FINAL" in sql
