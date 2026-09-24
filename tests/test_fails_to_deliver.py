"""SEC fails-to-deliver: a public-domain price and a settlement-failure count."""
from __future__ import annotations

from src.api import queries


def test_the_price_is_the_secs_own_and_so_redistributable():
    """Every other price on the platform is vendor-scraped and may be displayed
    but not resold. This one is published by the SEC, which is why the dataset
    is worth serving at all — so it must not land in a non-redistributable
    table by accident."""
    from src.api.licensing import dataset_is_redistributable
    assert dataset_is_redistributable("ftd")
    assert dataset_is_redistributable("fails_to_deliver")


def test_one_row_per_settlement_date():
    """A ticker can carry more than one CUSIP across a history, and a
    re-ingested file repeats rows until the table merges."""
    sql, _ = queries.fails_to_deliver("AAPL")
    assert "GROUP BY settlement_date" in sql
    assert "argMax(quantity, ingested_at)" in sql
    assert "argMax(price, ingested_at)" in sql


def test_newest_first():
    sql, _ = queries.fails_to_deliver("AAPL")
    assert "ORDER BY settlement_date DESC" in sql


def test_a_plans_history_floor_still_applies():
    sql, params = queries.fails_to_deliver("AAPL", since="2025-01-01")
    assert "AND settlement_date >= {since:Date}" in sql
    assert params["since"] == "2025-01-01"


def test_gaps_are_returned_as_gaps():
    """Coverage is a side effect of trading: a security with no fails on a date
    is absent. A day with no fails and a day outside coverage are the same
    absence here, and neither is a zero — so nothing is filled in."""
    sql, _ = queries.fails_to_deliver("AAPL")
    assert "WITH FILL" not in sql
    assert "ifNull" not in sql


def test_the_price_is_documented_as_settlement_dated():
    """US equities settle T+1, so the price on settlement date D is the close
    of the preceding trading day. Verified against eod_bars over August 2026:
    on the settlement date the median difference is 0.78% and 40% agree within
    half a percent; shifted back one day the median is exactly 0 and 96% agree.
    A caller that joins this to a trade-dated series without shifting compares
    yesterday's price to today's, so the rule is pinned here."""
    assert "settlement, not by trade" in queries.fails_to_deliver.__doc__
    assert "T+1" in queries.fails_to_deliver.__doc__
