"""The last three: closed positions (grid), smart-money + insider-confidence."""
from __future__ import annotations

import executors as E


def test_closed_positions_uses_holder_quarter_grid() -> None:
    sql = E.render("institutional_closed_positions")
    assert "CROSS JOIN quarters" in sql
    assert "LEFT JOIN agg" in sql
    assert "countIf(held_prev AND NOT held)" in sql


def test_smart_money_inlines_whitelist_and_percentiles() -> None:
    sql = E.render("smart_money_score")
    assert "holder_cik IN (1067983" in sql  # curated fund whitelist inlined
    assert "rank() OVER (PARTITION BY period_end ORDER BY nf)" in sql


def test_insider_confidence_blends_value_and_breadth() -> None:
    sql = E.render("insider_confidence_score")
    assert "uniqExactIf(insider_name, code = 'P')" in sql   # buyer breadth
    assert "0.7 * pv + 0.3 * pb" in sql
