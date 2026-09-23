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
    assert "e.nxt = 0 AND e.qi < l.mq" in sql
    assert "last_q AS (SELECT symbol, max(qi) AS mq FROM qs GROUP BY symbol)" in sql


def test_closed_positions_numbers_quarters_within_each_symbol() -> None:
    """The quarter grid must be per symbol, because settledness is.

    `_HOLD` admits a quarter carrying at least half the filers that symbol's
    best quarter does, and that lands differently per security: 12,892 symbols
    counted 2026-03-31 as settled, but only the 416 thinly held ones cleared
    the bar on 2026-06-30, where filings were still arriving. A grid numbered
    over all symbols at once let that in-progress quarter into every symbol's
    sequence, and each holder who had simply not filed yet was charged an exit
    into it — NVDA reported 5,740 closures for 2026-06-30, its entire
    prior-quarter filer base, against a true 306 the quarter before.
    """
    sql = E.render("institutional_closed_positions")
    assert "row_number() OVER (PARTITION BY symbol ORDER BY period_end) AS qi" in sql
    assert "SELECT DISTINCT symbol, period_end FROM agg" in sql
    # Every join back onto the grid has to carry the symbol, or the sequence
    # leaks across securities again.
    assert "ON a.symbol = q.symbol AND a.period_end = q.period_end" in sql
    assert "ON q.symbol = e.symbol AND q.qi = e.qi + 1" in sql


def test_smart_money_inlines_whitelist_and_percentiles() -> None:
    sql = E.render("smart_money_score")
    assert "holder_cik IN (1067983" in sql  # curated fund whitelist inlined
    assert "rank() OVER (PARTITION BY period_end ORDER BY nf)" in sql


def test_insider_confidence_blends_value_and_breadth() -> None:
    sql = E.render("insider_confidence_score")
    assert "uniqExactIf(insider_name, code = 'P')" in sql   # buyer breadth
    assert "0.7 * pv + 0.3 * pb" in sql
