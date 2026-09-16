"""The last three: closed positions (grid), smart-money + insider-confidence."""
from __future__ import annotations

import executors as E


def test_closed_positions_detects_gaps_without_materialising_a_grid() -> None:
    """A (symbol x holder x quarter) grid is ~10 billion rows at 14.6k symbols
    and 9.2k filers, and the query dies on the memory limit. The same absence is
    a gap in each holder's own quarter sequence."""
    sql = E.render("institutional_closed_positions")
    assert "CROSS JOIN" not in sql
    assert "leadInFrame(qi, 1, 0)" in sql
    assert "ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING" in sql, (
        "leadInFrame with the default frame cannot see forward")
    assert "e.nxt > e.qi + 1" in sql, "a two-quarter gap is an exit"


def test_closed_positions_does_not_call_the_newest_quarter_an_exit() -> None:
    """A holder whose last report is the newest quarter we hold has not sold —
    we simply have no filing yet, and a data gap must not read as a sale."""
    sql = E.render("institutional_closed_positions")
    assert "e.nxt = 0 AND e.qi < (SELECT mq FROM last_q)" in sql


def test_smart_money_inlines_whitelist_and_percentiles() -> None:
    sql = E.render("smart_money_score")
    assert "holder_cik IN (1067983" in sql  # curated fund whitelist inlined
    assert "rank() OVER (PARTITION BY period_end ORDER BY nf)" in sql


def test_insider_confidence_blends_value_and_breadth() -> None:
    sql = E.render("insider_confidence_score")
    assert "uniqExactIf(insider_name, code = 'P')" in sql   # buyer breadth
    assert "0.7 * pv + 0.3 * pb" in sql
