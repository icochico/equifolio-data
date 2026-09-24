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


def test_the_one_day_price_shift_is_documented_and_not_tied_to_settlement():
    """The price is the close of the day BEFORE the settlement date: joined on
    the settlement date the median difference against eod_bars is 0.78%,
    shifted back one day it is exactly 0.

    The shift does not track the settlement cycle, which is the tempting
    explanation and the wrong one. US equities moved T+2 -> T+1 in May 2024 and
    the one-day shift is exact on both sides — over 2023 Q1, squarely T+2, a
    two-day shift gives 1.19% where one day gives 0. Pinned so nobody "fixes"
    the shift the next time a settlement convention changes."""
    doc = queries.fails_to_deliver.__doc__
    assert "close of the day BEFORE" in doc
    assert "does not track the settlement cycle" in doc
