"""Windowing and downsampling apply to the vendor-bar relation only: the
13F-derived marks are already one row per fiscal quarter, so there is nothing
to sample. These pin `source="eod_bars"` rather than relying on the default,
which is `price_marks`.

Bounding the price grid that price-derived metrics are computed on."""
from __future__ import annotations

import pytest

from src.load.compute import _FREQ_BUCKETS, _prices_sql


def test_history_is_bounded_so_the_grid_cannot_grow_without_limit():
    """eod_bars reaches 1970 for some symbols. Multiplying that by ~109 metrics
    is what produced 128M rows and exhausted the server mid-rebuild."""
    sql = _prices_sql(years=10, frequency="daily", source="eod_bars")
    assert "subtractYears(today(), 10)" in sql
    assert "FROM eod_bars" in sql


def test_zero_years_means_no_floor():
    # An escape hatch for a deliberate full-history recompute.
    assert "subtractYears" not in _prices_sql(years=0, frequency="daily", source="eod_bars")


def test_weekly_and_monthly_collapse_to_one_bar_per_bucket():
    weekly = _prices_sql(years=10, frequency="weekly", source="eod_bars")
    assert "toMonday(dt)" in weekly and "GROUP BY symbol" in weekly
    assert "(symbol, dt) IN (" in weekly
    monthly = _prices_sql(years=10, frequency="monthly", source="eod_bars")
    assert "toStartOfMonth(dt)" in monthly


def test_downsampling_takes_the_LAST_bar_in_each_bucket():
    """Not the first, and not an average: the latest bar in the current bucket is
    today's value, and a metric reporting last month's close as current would be
    wrong on every screen that uses it."""
    sql = _prices_sql(years=10, frequency="monthly", source="eod_bars")
    assert "max(dt)" in sql and "toStartOfMonth(dt)" in sql
    assert "min(dt)" not in sql and "avg(" not in sql


def test_daily_is_left_completely_ungrouped():
    sql = _prices_sql(years=10, frequency="daily", source="eod_bars")
    assert "GROUP BY" not in sql and "IN (" not in sql


def test_symbol_scoping_survives_the_window_clause():
    """Batched rebuilds depend on this: losing the IN (...) would silently make
    every batch recompute the whole universe."""
    sql = _prices_sql(["AAPL", "MU"], years=10, frequency="weekly", source="eod_bars")
    # Both the outer row selection and the IN set must be scoped, or a batch
    # would compute against the whole universe.
    assert sql.count("symbol IN ('AAPL', 'MU')") == 2
    assert sql.count("subtractYears") == 2, "the window applies on both sides"


def test_an_unknown_frequency_fails_loudly():
    # A typo must not silently fall back to daily and re-create the problem.
    with pytest.raises(ValueError, match="METRIC_PRICE_FREQUENCY"):
        _prices_sql(frequency="hourly", source="eod_bars")


def test_the_supported_frequencies_are_exactly_these():
    assert sorted(_FREQ_BUCKETS) == ["daily", "monthly", "weekly"]


def test_no_aggregate_is_exposed_as_a_selected_column():
    """Executors filter and ASOF-join on `dt`. If `dt` is an aggregate alias,
    ClickHouse pushes those predicates into the aggregation and rejects every
    one with ILLEGAL_AGGREGATION ("Aggregate function argMax(dt, dt) AS dt is
    found in WHERE"). Wrapping in a subquery does NOT help — pushdown goes right
    through it — so the rows are chosen by an IN set instead."""
    sql = _prices_sql(years=10, frequency="weekly", source="eod_bars")
    assert sql.startswith("SELECT symbol, dt, close, adj_close, high, low, volume FROM eod_bars")
    assert "argMax" not in sql
    select_list = sql.split(" FROM ")[0]
    assert "max(" not in select_list, "aggregates belong in the IN set, not the projection"
    assert "(symbol, dt) IN (" in sql


@pytest.mark.parametrize("frequency", ["daily", "weekly"])
def test_a_reloaded_bar_is_read_once(frequency):
    """A re-ingest leaves a second copy of a bar until the table merges. Read
    twice, a day counts double in every window: Marvell's six-month return came
    out -5.7% against +60.7%, and its RSI and volatility were off with it."""
    chs = pytest.importorskip("chdb.session")
    sess = chs.Session()
    try:
        # Sessions in one process share one in-memory database: a table another
        # test file, or the [daily] case, made is still here.
        sess.query("DROP TABLE IF EXISTS eod_bars")
        sess.query("CREATE TABLE eod_bars (symbol String, dt Date, close Float64, "
                   "adj_close Float64, high Float64, low Float64, volume Float64, "
                   "ingested_at DateTime DEFAULT now()) "
                   "ENGINE=ReplacingMergeTree(ingested_at) ORDER BY (symbol, dt)")
        for _ in range(2):  # separate inserts: separate parts, not yet merged
            sess.query("INSERT INTO eod_bars (symbol, dt, close, adj_close, high, low, volume) "
                       "VALUES ('MRVL', today() - 3, 250, 250, 251, 249, 1), "
                       "('MRVL', today() - 2, 252, 252, 253, 251, 1)")
        sql = _prices_sql(["MRVL"], years=1, frequency=frequency, source="eod_bars")
        rows = str(sess.query(f"SELECT dt FROM ({sql}) ORDER BY dt", "CSV")).split()
        assert len(rows) == len(set(rows)), rows
    finally:
        sess.close()
