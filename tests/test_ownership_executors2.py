"""Insider / activist / institutional-new executors over the ownership tables."""
from __future__ import annotations

import executors as E


def test_insider_open_market_and_180d_window() -> None:
    for mid in ["net_insider_shares", "net_insider_value", "insider_buy_sell_ratio",
                "ceo_net_buying", "avg_insider_buy_price"]:
        sql = E.render(mid)
        assert f"AS {mid}" in sql
        assert "txn_date > {as_of} - INTERVAL 180 DAY" in sql
        assert "filed <= {as_of}" in sql


def test_net_insider_is_buys_minus_sells() -> None:
    assert "sumIf(value, code = 'P') - sumIf(value, code = 'S')" in E.render("net_insider_value")


def test_ceo_net_buying_filters_role() -> None:
    assert "ILIKE '%CEO%'" in E.render("ceo_net_buying")


def test_activist_uses_latest_pct_per_filer() -> None:
    sql = E.render("activist_ownership_pct")
    assert "argMax(pct_of_class, filed)" in sql
    assert "max(latest_pct)" in sql


def test_activist_count_threshold_5pct() -> None:
    assert "countIf(latest_pct >= 5)" in E.render("activist_position_count")


def test_institutional_new_positions_uses_holder_lag() -> None:
    sql = E.render("institutional_new_positions")
    assert "lagInFrame(sh > 0) OVER (PARTITION BY symbol, holder_cik ORDER BY period_end)" in sql
    assert "countIf(held AND NOT held_prev)" in sql
