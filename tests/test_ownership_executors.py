"""13F institutional executors render correct aggregation SQL."""
from __future__ import annotations

import executors as E


def test_holders_count_distinct() -> None:
    sql = E.render("institutional_holders_count")
    assert "uniqExact(holder_cik)" in sql
    assert "institutional_holdings" in sql


def test_ownership_pct_asof_join_on_shares() -> None:
    sql = E.render("institutional_ownership_pct")
    assert "ASOF LEFT JOIN shares_outstanding" in sql
    assert "a.period_end >= s.period_end" in sql  # latest shares <= quarter


def test_net_flow_is_qoq_lag() -> None:
    sql = E.render("institutional_net_flow")
    assert "lagInFrame(agg)" in sql


def test_concentration_top10() -> None:
    sql = E.render("ownership_concentration")
    assert "row_number()" in sql
    assert "rn <= 10" in sql
