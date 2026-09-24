"""Disclosed 13F option positions — the nearest thing to a short disclosure."""
from __future__ import annotations

from src.api import queries


def test_ranked_on_value_not_shares():
    """Filers disagree about the units of the share column on option lines:
    376 of 387 managers reporting NVDA puts state underlying shares (a median
    of $174 each, which is the price) and eleven state something else. The
    dollar value is the filer's own figure and is consistent."""
    sql, _ = queries.option_positions("NVDA")
    assert "ORDER BY value DESC" in sql
    assert "ORDER BY shares" not in sql


def test_a_put_and_a_call_stay_separate_rows():
    """One manager holding both is holding two positions; grouping them would
    sum a bearish and a bullish bet into one meaningless number."""
    sql, _ = queries.option_positions("NVDA")
    assert "GROUP BY holder_cik, put_call" in sql


def test_the_side_filter_is_normalised():
    """'put', 'PUT' and 'Put' are one side, and the column stores 'Put'."""
    _, params = queries.option_positions("NVDA", put_call="put")
    assert params["side"] == "Put"


def test_an_amendment_supersedes_the_original():
    sql, _ = queries.option_positions("NVDA")
    assert "argMax(shares, filed)" in sql and "argMax(value, filed)" in sql


def test_a_quarter_still_filling_up_is_not_reported():
    """Filings arrive over 45+ days, so the newest quarter present is a thin
    slice of early filers — reporting it would show a handful of small managers
    as the largest option holders."""
    sql, _ = queries.option_positions("NVDA")
    assert "filers >= (SELECT max(filers) FROM q) / 2" in sql


def test_the_quarter_alias_does_not_shadow_the_filtered_column():
    """An aggregate sharing a name with a column the WHERE clause filters on is
    rejected outright (ILLEGAL_AGGREGATION) — the same shadowing that broke
    `min(filed) AS filed` in the earnings query."""
    sql, _ = queries.option_positions("NVDA")
    assert "max(period_end) AS quarter_end" in sql
    assert "max(period_end) AS period_end" not in sql
