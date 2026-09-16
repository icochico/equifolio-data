"""Per-stock sentiment components: the query that puts them on one timeline."""
from __future__ import annotations

from src.api import queries


def test_a_missing_metric_stays_null_rather_than_becoming_zero():
    """`anyIf` returns the type's zero when nothing matches. An RSI of 0.0 reads
    as maximum oversold — the strongest fear signal there is — when it really
    means the metric was never computed. Every gauge built on this would have
    shown extreme fear for every stock with no price history."""
    sql, _ = queries.sentiment_components("AAPL")
    assert "anyIfOrNull(" in sql
    assert "anyIf(v," not in sql, "the zero-returning variant must not be used"


def test_both_families_are_kept_on_one_axis():
    """Price measures go back years; options measures start the day capture
    began. An inner join would silently drop every date before that."""
    sql, _ = queries.sentiment_components("AAPL")
    assert "FULL OUTER JOIN" in sql
    assert "options_sentiment" in sql and "price_analytics" in sql


def test_the_window_is_bounded_and_parameterised():
    sql, params = queries.sentiment_components("aapl", days=90)
    assert params == {"symbol": "AAPL", "days": 90}
    assert "{days:UInt32}" in sql and "{symbol:String}" in sql


def test_price_measures_come_from_price_analytics_not_metric_values():
    """These need daily bars, so they cannot exist in `metric_values` — which is
    built from 24 quarterly price marks and is the redistributable table. Reading
    the wrong one returns a column of nulls forever; the endpoint shipped that
    way for a day and reported coverage price=0 with the data one table away."""
    sql, _ = queries.sentiment_components("AAPL")
    assert "price_analytics" in sql
    assert "FROM metric_values" not in sql, (
        "metric_values is redistributable and holds no daily price metrics"
    )


def test_neither_sentiment_source_is_the_redistributable_table():
    """Both families are display-only. If either ever resolved to
    `metric_values`, non-redistributable data would leak into a resellable
    table's read path."""
    sql, _ = queries.sentiment_components("AAPL")
    for table in ("price_analytics", "options_sentiment"):
        assert table in sql
